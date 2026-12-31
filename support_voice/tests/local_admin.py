"""Loopback-only mock of HiveMall admin login for UI tests; excluded from Docker."""

import hashlib
import secrets

from fastapi import FastAPI, Request


def local_mall(password: str):
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    sessions = set()
    digest = hashlib.md5(password.encode(), usedforsecurity=False).hexdigest()

    @app.post("/manage-api/v1/adminUser/login")
    async def login(request: Request):
        data = await request.json()
        if data.get("userName") == "admin" and secrets.compare_digest(
            str(data.get("passwordMd5", "")).encode(), digest.encode()
        ):
            token = secrets.token_hex(16)
            sessions.add(token)
            return {"resultCode": 200, "data": {"accessToken": token}}
        return {"resultCode": 500}

    @app.get("/manage-api/v1/adminUser/profile")
    async def profile(request: Request):
        if request.headers.get("token") in sessions:
            return {
                "resultCode": 200,
                "data": {"adminUserId": 1, "loginUserName": "admin", "locked": 0},
            }
        return {"resultCode": 419}

    @app.delete("/manage-api/v1/logout")
    async def logout(request: Request):
        sessions.discard(request.headers.get("token"))
        return {"resultCode": 200}

    return app
