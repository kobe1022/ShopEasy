import uvicorn

from shopeasy.shared.config import BACKEND_MOCK_PORT, SERVICE_HOST

if __name__ == "__main__":
    uvicorn.run("shopeasy.backend_mock.app:app", host=SERVICE_HOST, port=BACKEND_MOCK_PORT)
