#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include <wincrypt.h>
#include "TrustStore.h"

#include <stdint.h>
#include <stdlib.h>
#include <string.h>

typedef PCCERT_CONTEXT(WINAPI* BtrcCertEnumCertificatesInStoreFn)(HCERTSTORE, PCCERT_CONTEXT);
typedef BOOL(WINAPI* BtrcCertFreeCertificateContextFn)(PCCERT_CONTEXT);
struct WinAnchorIterator {
    HCERTSTORE store;
    BtrcCertEnumCertificatesInStoreFn next;
    PCCERT_CONTEXT current;
};

static int winAnchorNext(void* opaque, const unsigned char** bytes, unsigned int* length) {
    struct WinAnchorIterator* iterator = opaque;
    iterator->current = iterator->next(iterator->store, iterator->current);
    if (!iterator->current) {
        DWORD reason = GetLastError();
        return reason == (DWORD)CRYPT_E_NOT_FOUND || reason == ERROR_NO_MORE_FILES ? 0 : -1;
    }
    if (iterator->current->dwCertEncodingType & X509_ASN_ENCODING) {
        *bytes = iterator->current->pbCertEncoded;
        *length = (unsigned int)iterator->current->cbCertEncoded;
    }
    return 1;
}

static int winAnchorRead(void* file, unsigned char* data, int count) {
    DWORD read = 0;
    return ReadFile(file, data, (DWORD)count, &read, NULL) ? (int)read : -1;
}

#include "TrustStorePolicy.generated.h"

void btrcTlsWinBufferRelease(BtrcTlsWinBuffer buf) { winAnchorRelease(buf); }

int btrcTlsWinBufferLength(BtrcTlsWinBuffer buf) {
	return buf != NULL ? buf->length : 0;
}

const unsigned char* btrcTlsWinBufferBytes(BtrcTlsWinBuffer buf) {
	return (buf != NULL && buf->length > 0) ? buf->data : NULL;
}

static wchar_t* btrcTlsWinToWide(const char* utf8) {
	if (utf8 == NULL || utf8[0] == '\0') { return NULL; }
	int needed = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, utf8, -1, NULL, 0);
	if (needed <= 0) { return NULL; }
	wchar_t* wide = (wchar_t*)malloc((size_t)needed * sizeof(wchar_t));
	if (wide == NULL) { return NULL; }
	if (MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, utf8, -1, wide, needed) != needed) {
		free(wide);
		return NULL;
	}
	return wide;
}

BtrcTlsWinBuffer btrcTlsWinReadFile(const char* path) {
	wchar_t* wide = btrcTlsWinToWide(path);
	if (wide == NULL) { return NULL; }
	HANDLE file = CreateFileW(wide, GENERIC_READ, FILE_SHARE_READ, NULL, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL);
	free(wide);
	if (file == INVALID_HANDLE_VALUE) { return NULL; }
	LARGE_INTEGER size;
	BtrcTlsWinBuffer result = GetFileType(file) == FILE_TYPE_DISK && GetFileSizeEx(file, &size)
		? winAnchorFile(file, size.QuadPart) : NULL;
	CloseHandle(file);
	return result;
}

int btrcTlsWinIsDirectory(const char* path) {
	wchar_t* wide = btrcTlsWinToWide(path);
	if (wide == NULL) { return 0; }
	DWORD attr = GetFileAttributesW(wide);
	free(wide);
	return (attr != INVALID_FILE_ATTRIBUTES && (attr & FILE_ATTRIBUTE_DIRECTORY) != 0) ? 1 : 0;
}

int btrcTlsWinStatStatus(const char* path) {
	wchar_t* wide = btrcTlsWinToWide(path);
	if (wide == NULL) { return -1; }
	DWORD attr = GetFileAttributesW(wide);
	free(wide);
	if (attr != INVALID_FILE_ATTRIBUTES) { return 1; }
	DWORD err = GetLastError();
	return (err == ERROR_FILE_NOT_FOUND || err == ERROR_PATH_NOT_FOUND) ? 0 : -1;
}

/* Dynamically load crypt32.dll so consumers do not import crypt32 unless TLS runs. */
BtrcTlsWinBuffer btrcTlsWinSystemAnchors(void) {
	HMODULE crypt32 = LoadLibraryA("crypt32.dll");
	if (crypt32 == NULL) { return NULL; }

	typedef HCERTSTORE(WINAPI* BtrcCertOpenSystemStoreWFn)(HCRYPTPROV_LEGACY, LPCWSTR);
	typedef BOOL(WINAPI* BtrcCertCloseStoreFn)(HCERTSTORE, DWORD);

	BtrcCertOpenSystemStoreWFn openStore = NULL;
	BtrcCertEnumCertificatesInStoreFn enumCerts = NULL;
	BtrcCertCloseStoreFn closeStore = NULL;
	BtrcCertFreeCertificateContextFn release = NULL;

	FARPROC pOpen = GetProcAddress(crypt32, "CertOpenSystemStoreW");
	FARPROC pEnum = GetProcAddress(crypt32, "CertEnumCertificatesInStore");
	FARPROC pClose = GetProcAddress(crypt32, "CertCloseStore");
	FARPROC pFree = GetProcAddress(crypt32, "CertFreeCertificateContext");
	if (pOpen == NULL || pEnum == NULL || pClose == NULL || pFree == NULL) {
		FreeLibrary(crypt32);
		return NULL;
	}
	memcpy(&release, &pFree, sizeof(release));
	memcpy(&openStore, &pOpen, sizeof(openStore));
	memcpy(&enumCerts, &pEnum, sizeof(enumCerts));
	memcpy(&closeStore, &pClose, sizeof(closeStore));

	HCERTSTORE store = openStore(0, L"ROOT");
	if (store == NULL) {
		FreeLibrary(crypt32);
		return NULL;
	}

	struct WinAnchorIterator iterator = {store, enumCerts, NULL};
	BtrcTlsWinBuffer out = winAnchorCollect(&iterator);
	if (iterator.current != NULL) { release(iterator.current); }
	closeStore(store, 0);
	FreeLibrary(crypt32);
	return out;
}
