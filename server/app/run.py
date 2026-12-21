"""启动入口：python -m app.run"""
import uvicorn

from app.config import settings

if __name__ == "__main__":
    uvicorn.run(
        "app.main:app",
        host="127.0.0.1",
        port=3000,
        reload=False,
        log_level="info",
    )
