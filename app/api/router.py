from fastapi import APIRouter

from app.api.routes import ai, auth, chat, deliveries, health, mcp

api_router = APIRouter(prefix="/api/v1")
api_router.include_router(health.router)
api_router.include_router(auth.router)
api_router.include_router(deliveries.router)
api_router.include_router(chat.router)
api_router.include_router(ai.router)
api_router.include_router(mcp.router)
