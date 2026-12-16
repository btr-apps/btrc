#include "MappedFileNative.h"

#include <stdlib.h>
#if defined(_WIN32)
#include <windows.h>
#else
#include <fcntl.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>
#endif

struct BtrcMappedRegion {
	unsigned char *data;
	long long size;
};

BtrcMappedRegion *btrcMappedFileOpen(const char *path) {
	if (!path || path[0] == '\0') { return NULL; }
#if !defined(_WIN32)
	int fd = open(path, O_RDONLY);
	if (fd < 0) { return NULL; }
	struct stat st;
	if (fstat(fd, &st) != 0 || !S_ISREG(st.st_mode) || st.st_size < 0 || (uintmax_t)st.st_size > (uintmax_t)SIZE_MAX) {
		close(fd);
		return NULL;
	}
	long long len = (long long)st.st_size;
	BtrcMappedRegion *region = (BtrcMappedRegion *)calloc(1, sizeof(BtrcMappedRegion));
	if (!region) {
		close(fd);
		return NULL;
	}
	if (len <= 0LL) {
		close(fd);
		region->data = NULL;
		region->size = 0LL;
		return region;
	}
	void *ptr = mmap(NULL, (size_t)len, PROT_READ, MAP_PRIVATE, fd, 0);
	close(fd);
	if (ptr == MAP_FAILED) {
		free(region);
		return NULL;
	}
	region->data = (unsigned char *)ptr;
	region->size = len;
	return region;
#else
	/* CreateFileMappingW and MapViewOfFile: the view stays valid after both
	 * handles close, and the pages are the file's, never a heap copy. */
	int units = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, path, -1, NULL, 0);
	if (units <= 0) { return NULL; }
	wchar_t *wide = (wchar_t *)malloc((size_t)units * sizeof(wchar_t));
	if (!wide) { return NULL; }
	if (MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, path, -1, wide, units) != units) {
		free(wide);
		return NULL;
	}
	HANDLE file = CreateFileW(wide, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, NULL, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL);
	free(wide);
	if (file == INVALID_HANDLE_VALUE) { return NULL; }
	LARGE_INTEGER length;
	if (GetFileType(file) != FILE_TYPE_DISK || !GetFileSizeEx(file, &length) || length.QuadPart < 0) {
		CloseHandle(file);
		return NULL;
	}
	if ((unsigned long long)length.QuadPart > (unsigned long long)(SIZE_MAX)) {
		CloseHandle(file);
		return NULL;
	}
	BtrcMappedRegion *region = (BtrcMappedRegion *)calloc(1, sizeof(BtrcMappedRegion));
	if (!region) {
		CloseHandle(file);
		return NULL;
	}
	if (length.QuadPart == 0) {
		/* A mapping of an empty file is an error in Win32; an empty region is not. */
		CloseHandle(file);
		return region;
	}
	HANDLE mapping = CreateFileMappingW(file, NULL, PAGE_READONLY, 0, 0, NULL);
	CloseHandle(file);
	if (mapping == NULL) {
		free(region);
		return NULL;
	}
	void *view = MapViewOfFile(mapping, FILE_MAP_READ, 0, 0, (SIZE_T)length.QuadPart);
	CloseHandle(mapping);
	if (view == NULL) {
		free(region);
		return NULL;
	}
	region->data = (unsigned char *)view;
	region->size = (long long)length.QuadPart;
	return region;
#endif
}

void btrcMappedFileClose(BtrcMappedRegion *region) {
	if (!region) { return; }
	if (region->data) {
#if defined(_WIN32)
		(void)UnmapViewOfFile((const void *)region->data);
#else
		munmap((void *)region->data, (size_t)region->size);
#endif
	}
	free(region);
}

long long btrcMappedFileSize(const BtrcMappedRegion *region) { return region ? region->size : 0LL; }

const unsigned char *btrcMappedFileData(const BtrcMappedRegion *region) { return region ? region->data : NULL; }
