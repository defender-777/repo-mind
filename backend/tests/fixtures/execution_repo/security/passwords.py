def verify_password(password, password_hash):
    return compare_hash(password, password_hash)
