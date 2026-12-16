#import "AppKitFilePicker.h"
#import <AppKit/AppKit.h>
#import <UniformTypeIdentifiers/UniformTypeIdentifiers.h>
#include <stdlib.h>
#include <string.h>

static void appleAddExtension(void* types, void* seen, const char* text, size_t length) {
	NSString* ext = [[NSString alloc] initWithBytes:text length:length encoding:NSUTF8StringEncoding];
	if (ext == nil) { return; }
	NSString* lower = ext.lowercaseString;
	if (![(NSMutableSet*)seen containsObject:lower]) {
		[(NSMutableSet*)seen addObject:lower];
		UTType* type = [UTType typeWithFilenameExtension:lower];
		if (type != nil) { [(NSMutableArray*)types addObject:type]; }
	}
	[ext release];
}

#include "../Apple/FilePickerPolicy.generated.h"

static const char* macPickerPath(void* selection, int index, bool multiple) {
	NSURL* url = multiple ? [(NSArray*)selection objectAtIndex:(NSUInteger)index] : (NSURL*)selection;
	return url.fileSystemRepresentation;
}

static void macPanelCancel(void* panel) { [(NSSavePanel*)panel cancel:nil]; }
static void macPanelRelease(void* panel) { [(NSSavePanel*)panel release]; }
#include "AppKitFilePickerPolicy.generated.h"

static NSString* utf8String(const char* text) {
	if (text == NULL) { return nil; }
	return [[NSString alloc] initWithUTF8String:text];
}

static NSArray<UTType*>* buildAllowedTypes(const char* filters, bool includeFolders) {
	if (filters == NULL || filters[0] == '\0') { return nil; }
	NSMutableArray<UTType*>* types = [[NSMutableArray alloc] init];
	NSMutableSet<NSString*>* seen = [[NSMutableSet alloc] init];
	appleExtensions(types, seen, filters);
	[seen release];
	if ([types count] == 0) {
		[types release];
		return nil;
	}
	if (includeFolders && ![types containsObject:UTTypeFolder]) {
		[types addObject:UTTypeFolder];
	}
	return types;
}

static BtrcMacFilePickerResult* configurePanel(
	ApplePickerMode options,
	const char* title,
	const char* prompt,
	const char* initialDirectory,
	const char* defaultName,
	const char* filters,
	bool canCreateDirectories,
	int maximumPathBytes,
	NSSavePanel** outPanel
) {
	const char* error = macPickerValidation(options.supported, title, prompt, maximumPathBytes);
	if (error != NULL) { return macPickerResult(MAC_PICKER_FAILED, error); }
	NSString* nsTitle = utf8String(title);
	NSString* nsPrompt = utf8String(prompt);
	if (nsTitle == nil || nsPrompt == nil) {
		[nsTitle release];
		[nsPrompt release];
		return macPickerResult(MAC_PICKER_FAILED, "file picker text is not valid UTF-8 or could not be allocated");
	}
	NSOpenPanel* openPanel = options.save ? nil : [NSOpenPanel openPanel];
	NSSavePanel* panel = options.save ? [NSSavePanel savePanel] : openPanel;
	if (panel == nil) {
		[nsTitle release];
		[nsPrompt release];
		return macPickerResult(MAC_PICKER_UNAVAILABLE, "file picker is unavailable");
	}
	[panel setTitle:nsTitle];
	[panel setPrompt:nsPrompt];
	[panel setCanCreateDirectories:canCreateDirectories ? YES : NO];
	[nsTitle release];
	[nsPrompt release];

	if (macPickerHasText(filters)) {
		NSArray<UTType*>* allowedTypes = buildAllowedTypes(filters, options.files && options.folders);
		if (allowedTypes != nil) {
			[panel setAllowedContentTypes:allowedTypes];
			[allowedTypes release];
		}
	}

	if (openPanel != nil) {
		[openPanel setCanChooseFiles:options.files];
		[openPanel setCanChooseDirectories:options.folders];
		[openPanel setAllowsMultipleSelection:options.multiple];
		[openPanel setResolvesAliases:YES];
	} else if (macPickerHasText(defaultName)) {
		NSString* nsDefaultName = utf8String(defaultName);
		if (nsDefaultName == nil) { return macPickerResult(MAC_PICKER_FAILED, "default filename is not valid UTF-8"); }
		[panel setNameFieldStringValue:nsDefaultName];
		[nsDefaultName release];
	}

	if (macPickerHasText(initialDirectory)) {
		NSString* nsInitial = utf8String(initialDirectory);
		if (nsInitial == nil) { return macPickerResult(MAC_PICKER_FAILED, "initial directory is not valid UTF-8"); }
		NSURL* dirURL = [NSURL fileURLWithPath:nsInitial isDirectory:YES];
		[nsInitial release];
		if (dirURL == nil) { return macPickerResult(MAC_PICKER_FAILED, "initial directory could not be represented"); }
		[panel setDirectoryURL:dirURL];
	}

	*outPanel = panel;
	return NULL;
}

static BtrcMacFilePickerResult* collectPanelResult(NSSavePanel* panel, bool multiple, int limit, NSModalResponse response) {
	BOOL accepted = response == NSModalResponseOK;
	BOOL cancelled = response == NSModalResponseCancel || response == NSModalResponseAbort;
	if (accepted && multiple) {
		NSArray<NSURL*>* urls = [(NSOpenPanel*)panel URLs];
		return macPickerCollect(urls, urls.count, true, limit, accepted, cancelled);
	}
	NSURL* url = accepted ? panel.URL : nil;
	return macPickerCollect(url, url == nil ? 0u : 1u, false, limit, accepted, cancelled);
}

BtrcMacFilePickerResult* btrcMacFilePickerRun(
	int mode,
	const char* title,
	const char* prompt,
	const char* initialDirectory,
	const char* defaultName,
	const char* filters,
	bool canCreateDirectories,
	int maximumPathBytes
) {
	@autoreleasepool {
		@try {
			NSSavePanel* panel = nil;
			ApplePickerMode options = applePickerMode(mode, true);
			BtrcMacFilePickerResult* failure = configurePanel(
				options, title, prompt, initialDirectory, defaultName, filters,
				canCreateDirectories, maximumPathBytes, &panel
			);
			if (failure != NULL || panel == nil) { return failure; }
			return collectPanelResult(panel, options.multiple, maximumPathBytes, [panel runModal]);
		} @catch (NSException* exception) {
			return macPickerException(exception.reason.UTF8String);
		}
	}
}

int btrcMacFilePickerState(const BtrcMacFilePickerResult* result) { return result == NULL ? MAC_PICKER_FAILED : result->state; }

int btrcMacFilePickerPathCount(const BtrcMacFilePickerResult* result) { return result == NULL ? 0 : result->pathCount; }

const char* btrcMacFilePickerPathAt(const BtrcMacFilePickerResult* result, int index) {
	return macPickerPathAt(result, index);
}

const char* btrcMacFilePickerError(const BtrcMacFilePickerResult* result) {
	if (result == NULL || result->error == NULL) { return ""; }
	return result->error;
}

void btrcMacFilePickerRelease(BtrcMacFilePickerResult* result) { macPickerDrop(result); }

BtrcMacFilePickerSession* btrcMacFilePickerStartAsync(
	int mode,
	const char* title,
	const char* prompt,
	const char* initialDirectory,
	const char* defaultName,
	const char* filters,
	bool canCreateDirectories,
	int maximumPathBytes
) {
	ApplePickerMode options = applePickerMode(mode, true);
	BtrcMacFilePickerSession* session = macPickerStart(maximumPathBytes, options.multiple);
	if (session == NULL) { return NULL; }
	@autoreleasepool {
		@try {
			NSSavePanel* panel = nil;
			session->result = configurePanel(
				options, title, prompt, initialDirectory, defaultName, filters,
				canCreateDirectories, maximumPathBytes, &panel
			);
			if (session->result != NULL || panel == nil) { return session; }
			macPickerBegin(session, [panel retain]);
			[panel beginWithCompletionHandler:^(NSModalResponse response) {
				@try {
					if (macPickerState(session) == MAC_PICKER_PENDING) {
						session->result = collectPanelResult(session->panel, session->multiple, session->maximumPathBytes, response);
					}
				} @catch (NSException* exception) {
					session->result = macPickerException(exception.reason.UTF8String);
				}
				macPickerComplete(session);
			}];
		} @catch (NSException* exception) {
			macPickerFailed(session, exception.reason.UTF8String);
		}
	}
	return session;
}

int btrcMacFilePickerAsyncState(const BtrcMacFilePickerSession* session) { return macPickerState(session); }

BtrcMacFilePickerResult* btrcMacFilePickerAsyncResult(const BtrcMacFilePickerSession* session) {
	return session == NULL ? NULL : session->result;
}

void btrcMacFilePickerAsyncRelease(BtrcMacFilePickerSession* session) { macPickerCancel(session); }
