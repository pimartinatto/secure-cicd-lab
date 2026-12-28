import os
from fastapi import FastAPI

app = FastAPI(title="secure-cicd-lab")
VERSION = os.getenv("APP_VERSION", "dev")


@app.get("/")
def root():
    return {"message": "Hello from secure-cicd-lab v2", "version": VERSION}


@app.get("/healthz")
def healthz():
    return {"status": "ok"}
