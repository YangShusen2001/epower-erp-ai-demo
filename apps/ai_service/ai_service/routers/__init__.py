from ai_service.routers.conversions import router as conversions_router
from ai_service.routers.health import router as health_router
from ai_service.routers.knowledge import router as knowledge_router
from ai_service.routers.tracking import router as tracking_router

__all__ = ["conversions_router", "health_router", "knowledge_router", "tracking_router"]
