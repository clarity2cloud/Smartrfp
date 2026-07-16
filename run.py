"""
Server startup script for SmartRFP Backend
"""
import uvicorn
from app.config import settings

if __name__ == "__main__":
    uvicorn.run(
        "app.main:app",
        host=settings.HOST,
        port=settings.PORT,
        reload=settings.DEBUG,
        log_level=settings.LOG_LEVEL.lower(),
        limit_max_requests=1000,
        timeout_keep_alive=120,
    )
