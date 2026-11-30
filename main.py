from dotenv import load_dotenv

load_dotenv()

from app import create_server  # noqa: E402

server = create_server()
app = server.app  # ASGI app handle for uvicorn (single process only; see README)

if __name__ == "__main__":
    server.run()
