from db.users import create_user, get_user_by_email
from security.passwords import verify_password
from security.tokens import generate_access_token


def authenticate_user(payload):
    user = get_user_by_email(payload["email"])
    if user and verify_password(payload["password"], user["password_hash"]):
        return generate_access_token(user)
    return None


def register_user(payload):
    existing = get_user_by_email(payload["email"])
    if existing:
        return None
    return create_user(payload)
