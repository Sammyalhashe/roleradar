import truststore


def use_system_trust_store() -> None:
    """Verify TLS against the OS trust store so private/corporate CAs work, not just certifi."""
    truststore.inject_into_ssl()
