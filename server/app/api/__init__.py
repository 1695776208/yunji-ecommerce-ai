from fastapi import APIRouter

from app.api import (
    acquisition,
    agent_monitor,
    chat,
    collect,
    content,
    dashboard,
    inventory,
    knowledge,
    ops,
    orders,
    pay,
    posters,
    products,
    shop,
    showcase,
    storyboards,
    system,
    uploads,
    videos,
)

api_router = APIRouter()
api_router.include_router(dashboard.router)
api_router.include_router(products.router)
api_router.include_router(collect.router)
api_router.include_router(knowledge.router)
api_router.include_router(content.router)
api_router.include_router(posters.router)
api_router.include_router(storyboards.router)
api_router.include_router(orders.router)
api_router.include_router(pay.router)
api_router.include_router(shop.router)
api_router.include_router(showcase.router)
api_router.include_router(acquisition.router)
api_router.include_router(chat.router)
api_router.include_router(ops.router)
api_router.include_router(inventory.router)
api_router.include_router(uploads.router)
api_router.include_router(videos.router)
api_router.include_router(system.router)
api_router.include_router(agent_monitor.router)

__all__ = ["api_router"]
