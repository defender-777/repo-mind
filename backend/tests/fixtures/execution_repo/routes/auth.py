from services.auth import authenticate_user, register_user


@app.post("/api/login")
def login(payload):
    token = authenticate_user(payload)
    return token_response(token)


@app.post("/api/register")
def register(payload):
    return register_user(payload)
