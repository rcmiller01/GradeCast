from fastapi import APIRouter, Depends

from app.api.dependencies import get_settings
from app.config import Settings

router = APIRouter(prefix="/public-endpoint", tags=["public"])


@router.get("", summary="Get public IP and exposed port")
def get_public_endpoint(settings: Settings = Depends(get_settings)):
    # v0.1: always local
    return {
        "public_ip": "127.0.0.1",
        "port": settings.bind_port,
        "url": f"http://127.0.0.1:{settings.bind_port}",
    }
