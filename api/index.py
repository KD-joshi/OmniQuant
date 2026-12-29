from backend.main import app

# Vercel expects a handler named 'app' from the entry point.
# FastAPI's ASGI app is directly compatible with Vercel's Python runtime.
__all__ = ["app"]
