/* btrc-native-justification: abi - CertEnumCertificatesInStore frees the previous CERT_CONTEXT it is given, HCERTSTORE is an untyped pointer and the DER sits behind a CERT_CONTEXT pointer field, and no projection expresses a consumed argument or a byte field of a borrowed record, so this cursor walks the ROOT store and lends each encoding to a copied result. */
#ifndef BTRC_STDLIB_TLS_WINDOWS_ROOT_STORE_H
#define BTRC_STDLIB_TLS_WINDOWS_ROOT_STORE_H

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include <wincrypt.h>
#include <stdlib.h>

typedef struct BtrcTlsWinRootCursorStorage {
	HCERTSTORE store;
	PCCERT_CONTEXT current;
} *BtrcTlsWinRootCursor;

static inline void btrcTlsWinRootClose(BtrcTlsWinRootCursor cursor) {
	if (cursor == NULL) { return; }
	if (cursor->current != NULL) { CertFreeCertificateContext(cursor->current); }
	CertCloseStore(cursor->store, 0);
	free(cursor);
}

static inline BtrcTlsWinRootCursor btrcTlsWinRootOpen(void) {
	HCERTSTORE store = CertOpenSystemStoreW(0, L"ROOT");
	if (store == NULL) { return NULL; }
	BtrcTlsWinRootCursor cursor = (BtrcTlsWinRootCursor)calloc(1, sizeof(*cursor));
	if (cursor == NULL) {
		CertCloseStore(store, 0);
		return NULL;
	}
	cursor->store = store;
	return cursor;
}

/* 1 for the next certificate, 0 after the last one, -1 when enumeration failed. */
static inline int btrcTlsWinRootNext(BtrcTlsWinRootCursor cursor) {
	cursor->current = CertEnumCertificatesInStore(cursor->store, cursor->current);
	if (cursor->current != NULL) { return 1; }
	DWORD reason = GetLastError();
	return reason == (DWORD)CRYPT_E_NOT_FOUND || reason == ERROR_NO_MORE_FILES ? 0 : -1;
}

/* The current DER length, or 0 when it is not an X.509 encoding. */
static inline int btrcTlsWinRootLength(BtrcTlsWinRootCursor cursor) {
	PCCERT_CONTEXT current = cursor->current;
	if (current == NULL || (current->dwCertEncodingType & X509_ASN_ENCODING) == 0 || current->cbCertEncoded > 0x7fffffffu) { return 0; }
	return (int)current->cbCertEncoded;
}

static inline const unsigned char* btrcTlsWinRootBytes(BtrcTlsWinRootCursor cursor) {
	return btrcTlsWinRootLength(cursor) > 0 ? cursor->current->pbCertEncoded : NULL;
}

#endif
