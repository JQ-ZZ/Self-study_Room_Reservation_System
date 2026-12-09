from __future__ import annotations

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request

from ..auth import DEMO_USERS, CurrentUser, create_token, get_current_user
from ..schemas import LoginRequest, TokenOut, UserOut

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/login", response_model=TokenOut)
def login(payload: LoginRequest, request: Request) -> TokenOut:
    """演示用登录。正式环境由成员 C 的认证服务签发 JWT，M2 只负责验签。"""
    settings = request.app.state.settings
    if settings.common_base_url:
        if not payload.password:
            raise HTTPException(401, "请使用统一账号和密码登录")
        try:
            with httpx.Client(timeout=5, trust_env=False) as client:
                response = client.post(settings.common_base_url + "/api/auth/login", json=payload.model_dump())
        except httpx.TransportError as exc:
            raise HTTPException(503, "公共认证服务暂不可用") from exc
        if response.status_code != 200:
            raise HTTPException(response.status_code, "登录失败")
        result = response.json()
        user = result["user"]
        role = "approver_l1" if user["role"] == "approver" else user["role"]
        return TokenOut(access_token=result["access_token"],
                        user=UserOut(id=user["id"], name=user["display_name"], roles=[role]))
    if not settings.demo_mode:
        raise HTTPException(503, "尚未配置公共认证")
    user = DEMO_USERS.get(payload.username)
    if user is None:
        raise HTTPException(status_code=404, detail="演示账号不存在")
    return TokenOut(
        access_token=create_token(settings, payload.username),
        user=UserOut(id=payload.username, name=user["name"], roles=user["roles"]),
    )


@router.get("/me", response_model=UserOut)
def me(user: CurrentUser = Depends(get_current_user)) -> UserOut:
    return UserOut(id=user.id, name=user.name, roles=user.roles)


@router.get("/demo-users")
def demo_users(request: Request) -> dict:
    if request.app.state.settings.common_base_url or not request.app.state.settings.demo_mode:
        raise HTTPException(404, "统一模式不提供演示身份")
    return {
        "items": [
            {"id": uid, "name": data["name"], "roles": data["roles"]}
            for uid, data in DEMO_USERS.items()
        ]
    }
