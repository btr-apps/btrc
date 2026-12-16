/* An indexed CA directory admits only certificates that OpenSSL could find
 * under their canonical subject hash. A filename that merely resembles an
 * index is insufficient. The digest here locates a file; JSSE still performs
 * certificate-chain authentication. */
#include "JSSEName.h"
#include <stdlib.h>
#include <string.h>

#include "JSSENamePolicy.generated.h"

int btrcJSSESubjectIndex(JNIEnv *env, jobject certificate, uint32_t *hash) {
    jclass x509 = (*env)->FindClass(env, "java/security/cert/X509Certificate");
    if (!x509) return -2;
    jmethodID subject = (*env)->GetMethodID(env, x509, "getSubjectX500Principal", "()Ljavax/security/auth/x500/X500Principal;");
    if (!subject) return -2;
    jobject principal = (*env)->CallObjectMethod(env, certificate, subject);
    if ((*env)->ExceptionCheck(env) || !principal) return -2;
    jclass x500 = (*env)->GetObjectClass(env, principal);
    if (!x500) return -2;
    jmethodID encoded = (*env)->GetMethodID(env, x500, "getEncoded", "()[B");
    if (!encoded) return -2;
    jbyteArray der = (*env)->CallObjectMethod(env, principal, encoded);
    if ((*env)->ExceptionCheck(env) || !der) return -2;
    jsize length = (*env)->GetArrayLength(env, der);
    jbyte *original = (*env)->GetByteArrayElements(env, der, NULL);
    if (!original) return -2;
    NameBytes name = {0};
    int ok = jsseCanonicalName(&name, (const unsigned char *)original, (size_t)length);
    (*env)->ReleaseByteArrayElements(env, der, original, JNI_ABORT);
    if (!ok) { free(name.p); return -2; }
    jbyteArray data = (*env)->NewByteArray(env, (jsize)name.n);
    if (data && name.n) (*env)->SetByteArrayRegion(env, data, 0, (jsize)name.n, (const jbyte *)name.p);
    free(name.p);
    if ((*env)->ExceptionCheck(env) || !data) return -2;
    jclass md = (*env)->FindClass(env, "java/security/MessageDigest");
    if (!md) return -2;
    jmethodID instance = (*env)->GetStaticMethodID(env, md, "getInstance", "(Ljava/lang/String;)Ljava/security/MessageDigest;");
    if (!instance) return -2;
    jstring algorithm = (*env)->NewStringUTF(env, "SHA-1");
    if (!algorithm) return -2;
    jobject sha = (*env)->CallStaticObjectMethod(env, md, instance, algorithm);
    if ((*env)->ExceptionCheck(env) || !sha) return -2;
    jmethodID digest = (*env)->GetMethodID(env, md, "digest", "([B)[B");
    if (!digest) return -2;
    jbyteArray result = (*env)->CallObjectMethod(env, sha, digest, data);
    if ((*env)->ExceptionCheck(env) || !result || (*env)->GetArrayLength(env, result) < 4) return -2;
    unsigned char bytes[4];
    (*env)->GetByteArrayRegion(env, result, 0, 4, (jbyte *)bytes);
    if ((*env)->ExceptionCheck(env)) return -2;
    *hash = jsseNameHash(bytes);
    return 0;
}
