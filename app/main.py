import json
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from .engine import Engine

def create_app():
    app = FastAPI(title='Night Watch',docs_url=None,redoc_url=None,openapi_url=None)
    engine = Engine()

    @app.get('/health')
    async def health():
        return {'status':'ok'}

    @app.post('/decide')
    async def decide(request:Request):
        def reject_constant(token):
            raise ValueError(token)
        try:
            body=json.loads(await request.body(),parse_constant=reject_constant)
        except (ValueError,UnicodeError,RecursionError):
            return JSONResponse({'error':'MALFORMED_JSON'},status_code=400)
        status,result=await engine.decide(body)
        return JSONResponse(result,status_code=status)

    return app

app=create_app()
