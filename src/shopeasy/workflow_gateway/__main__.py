import uvicorn

from shopeasy.shared.config import SERVICE_HOST, WORKFLOW_GATEWAY_PORT

if __name__ == "__main__":
    # ohne reload: sonst laeuft der Event-Consumer doppelt
    uvicorn.run(
        "shopeasy.workflow_gateway.app:app",
        host=SERVICE_HOST,
        port=WORKFLOW_GATEWAY_PORT,
    )
