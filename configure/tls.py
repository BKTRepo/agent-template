"""Verified TLS contexts that remain usable when ORM configuration is copied."""
import ssl


class VerifiedTLSContext(ssl.SSLContext):
    def __deepcopy__(self, memo):
        # Connection configs may be cloned by WRQ/Tortoise. The configured trust
        # context is shared read-only; SSLContext itself cannot be pickled.
        memo[id(self)] = self
        return self


def mysql_tls_context(ca='', cert='', key=''):
    context = VerifiedTLSContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    if ca:
        context.load_verify_locations(cafile=ca)
    else:
        context.load_default_certs(ssl.Purpose.SERVER_AUTH)
    if cert:
        context.load_cert_chain(certfile=cert, keyfile=key or None)
    return context
