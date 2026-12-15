def get_user_by_email(email):
    return database_lookup(email)


def create_user(payload):
    return database_insert(payload)


def countdown(value):
    if value <= 0:
        return 0
    return countdown(value - 1)
