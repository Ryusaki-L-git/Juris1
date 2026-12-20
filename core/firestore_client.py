import logging

_firestore_client = None


def get_firestore_client():
    """Return a Firestore client, initializing Firebase Admin on first use."""
    import firebase_admin
    from firebase_admin import credentials, firestore

    global _firestore_client
    if _firestore_client is not None:
        return _firestore_client

    from core.config import settings

    try:
        firebase_admin.get_app()
    except ValueError:
        cred = credentials.Certificate(settings.firebase_service_account)
        firebase_admin.initialize_app(
            cred, options={"projectId": settings.firebase_project_id}
        )
    _firestore_client = firestore.client()
    return _firestore_client


def reset_firestore_client() -> None:
    global _firestore_client
    _firestore_client = None


__all__ = ["get_firestore_client", "reset_firestore_client"]

