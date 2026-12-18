package dev.btrc.net;

import java.io.ByteArrayInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.Proxy;
import java.net.ProxySelector;
import java.net.Socket;
import java.net.SocketAddress;
import java.net.URI;
import java.net.UnknownHostException;
import java.security.KeyManagementException;
import java.security.cert.Certificate;
import java.security.cert.X509Certificate;
import java.util.Arrays;
import java.util.Iterator;
import javax.net.ssl.SSLContext;
import javax.net.ssl.SSLEngine;
import javax.net.ssl.SSLEngineResult;
import javax.net.ssl.SSLParameters;
import javax.net.ssl.SSLSocket;
import javax.net.ssl.TrustManagerFactory;
import javax.security.auth.x500.X500Principal;

/**
 * btrc-native-justification: abi — the JSSE steps the Java projection cannot express yet: casts, object arrays,
 * nested enums and a method named close.
 *
 * <p>Net.HTTP's Android transport (JSSESocket.btrc, JSSETrust.btrc, JSSETunnel.btrc) calls JSSE through the
 * projection and keeps every decision, loop, deadline and error mapping in btrc. Each method here does one step the
 * projection has no form for: a cast up or down (the projection has no class hierarchy), an object array or a List
 * (no object arrays, and java.util.List shares its simple name with btrc's List), a nested enum's name (no nested
 * classes), or Socket.close (it would clash with every owner's own close()). None of them decides anything.
 */
public final class Tls {
    private Tls() {
    }

    /** InetAddress.getAllByName as an iterator: the projection has no object arrays. */
    public static Iterator<InetAddress> addresses(String host) throws UnknownHostException {
        return Arrays.asList(InetAddress.getAllByName(host)).iterator();
    }

    /** The next address of an iterator from addresses, cast from Object. */
    public static InetAddress address(Iterator<?> addresses) {
        return (InetAddress) addresses.next();
    }

    /** ProxySelector.select as an iterator: java.util.List cannot be selected beside btrc's List. */
    public static Iterator<Proxy> routes(ProxySelector selector, URI destination) {
        return selector.select(destination).iterator();
    }

    /** The next route of an iterator from routes, cast from Object. */
    public static Proxy route(Iterator<?> routes) {
        return (Proxy) routes.next();
    }

    /** The name of Proxy.Type, a nested enum: "DIRECT", "HTTP" or "SOCKS". */
    public static String routeType(Proxy route) {
        return route.type().name();
    }

    /** A downcast; throws ClassCastException for another kind of address. */
    public static InetSocketAddress inetSocketAddress(SocketAddress address) {
        return (InetSocketAddress) address;
    }

    /** An upcast, for Socket.connect. */
    public static SocketAddress socketAddress(InetSocketAddress address) {
        return address;
    }

    /** Socket.close, which the projection cannot select beside the owner's own close(). */
    public static void closeSocket(Socket socket) throws IOException {
        socket.close();
    }

    /** A downcast of what SSLSocketFactory.createSocket returns. */
    public static SSLSocket secureSocket(Socket socket) {
        return (SSLSocket) socket;
    }

    /** SSLParameters.setApplicationProtocols with one protocol: it takes a String array. */
    public static void applicationProtocol(SSLParameters parameters, String protocol) {
        parameters.setApplicationProtocols(new String[] {protocol});
    }

    /** SSLContext.init with the factory's trust managers, an object array, and no key managers. */
    public static void trust(SSLContext context, TrustManagerFactory managers) throws KeyManagementException {
        context.init(null, managers.getTrustManagers(), null);
    }

    /** An upcast, for CertificateFactory.generateCertificate. */
    public static InputStream input(ByteArrayInputStream stream) {
        return stream;
    }

    /**
     * The subject of an X.509 certificate. A downcast, and X509Certificate cannot be selected beside btrc's own
     * X509Certificate class.
     */
    public static X500Principal subject(Certificate certificate) {
        return ((X509Certificate) certificate).getSubjectX500Principal();
    }

    /** The name of SSLEngineResult.HandshakeStatus, a nested enum. */
    public static String handshakeStatus(SSLEngine engine) {
        return engine.getHandshakeStatus().name();
    }

    /** The name of SSLEngineResult.Status, a nested enum. */
    public static String resultStatus(SSLEngineResult result) {
        return result.getStatus().name();
    }
}
