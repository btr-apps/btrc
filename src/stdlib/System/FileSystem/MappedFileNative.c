#include "MappedFileNative.h"

#include <stdbool.h>
#include <stdlib.h>
#if defined(_WIN32)
#include <windows.h>

static bool mappedOpenFile(const char *path, uintptr_t *file) {
	int units = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, path, -1, NULL, 0);
	if (units <= 0) return false;
	wchar_t *wide = malloc((size_t)units * sizeof(*wide));
	if (wide == NULL) return false;
	HANDLE handle = INVALID_HANDLE_VALUE;
	if (MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, path, -1, wide, units) == units) {
		handle = CreateFileW(wide, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
			NULL, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL);
	}
	free(wide);
	*file = (uintptr_t)handle;
	return handle != INVALID_HANDLE_VALUE;
}

static long long mappedExtent(uintptr_t file) {
	LARGE_INTEGER length;
	if (GetFileType((HANDLE)file) != FILE_TYPE_DISK || !GetFileSizeEx((HANDLE)file, &length)) return -1LL;
	return length.QuadPart;
}

static unsigned char *mappedView(uintptr_t file, size_t bytes) {
	HANDLE mapping = CreateFileMappingW((HANDLE)file, NULL, PAGE_READONLY, 0, 0, NULL);
	if (mapping == NULL) return NULL;
	void *view = MapViewOfFile(mapping, FILE_MAP_READ, 0, 0, bytes);
	CloseHandle(mapping);
	return view;
}

static void mappedReleaseFile(uintptr_t file) { CloseHandle((HANDLE)file); }
static void mappedUnview(unsigned char *data, size_t bytes) { (void)bytes; UnmapViewOfFile(data); }
#else
#include <fcntl.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>

static bool mappedOpenFile(const char *path, uintptr_t *file) {
	int fd = open(path, O_RDONLY);
	*file = (uintptr_t)fd;
	return fd >= 0;
}

static long long mappedExtent(uintptr_t file) {
	struct stat st;
	if (fstat((int)file, &st) != 0 || !S_ISREG(st.st_mode)) return -1LL;
	return (long long)st.st_size;
}

static unsigned char *mappedView(uintptr_t file, size_t bytes) {
	void *view = mmap(NULL, bytes, PROT_READ, MAP_PRIVATE, (int)file, 0);
	return view == MAP_FAILED ? NULL : view;
}

static void mappedReleaseFile(uintptr_t file) { close((int)file); }
static void mappedUnview(unsigned char *data, size_t bytes) { munmap(data, bytes); }
#endif

#include "MappedRegionPolicy.generated.h"

BtrcMappedRegion *btrcMappedFileOpen(const char *path) { return mappedRegionOpen(path); }
void btrcMappedFileClose(BtrcMappedRegion *region) { mappedRegionClose(region); }
long long btrcMappedFileSize(const BtrcMappedRegion *region) { return region ? region->size : 0LL; }
const unsigned char *btrcMappedFileData(const BtrcMappedRegion *region) { return region ? region->data : NULL; }
