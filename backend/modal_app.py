import modal
import os

# Define the container image with all necessary OS packages and Python libraries
# AND copy the local backend files inside the container directly
image = (
    modal.Image.debian_slim(python_version="3.11")
    .apt_install("ffmpeg", "curl", "unzip", "git")
    .run_commands(
        "curl -fsSL https://deno.land/install.sh | DENO_INSTALL=/usr/local sh",
        "git clone --depth 1 https://github.com/Brainicism/bgutil-ytdlp-pot-provider.git /opt/bgutil-pot",
        "cd /opt/bgutil-pot/server && /usr/local/bin/deno install --allow-scripts=npm:canvas --node-modules-dir=auto || /usr/local/bin/deno install --node-modules-dir=auto",
    )
    .pip_install(
        "groq",
        "openai",
        "supabase",
        "yt-dlp[default]",
        "bgutil-ytdlp-pot-provider",
        "fastapi",
        "uvicorn",
        "pydantic",
        "python-dotenv",
        "requests",
        "aiohttp",
        "python-multipart",
        "opencv-python-headless",
        "edge-tts",
        "ultralytics",
        "youtube-transcript-api",
        "boto3"
    )
    .env({
        "BUILD_ID": "20261218_v20",
        "SUPABASE_URL": "https://tmfpcjbskawwqjsxeoqs.supabase.co",
        "SUPABASE_KEY": "sb_publishable_jIPY8GPLnjhrJVqdmmDvlg_gbVrRxj6",
        "GROQ_API_KEY": os.getenv("GROQ_API_KEY", ""),
        "GEMINI_API_KEY": os.getenv("GEMINI_API_KEY", "")
    })
    .add_local_file(
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "main.py"),
        remote_path="/root/main.py"
    )
    .add_local_dir(
        os.path.dirname(os.path.abspath(__file__)),
        remote_path="/root/backend",
        ignore=["venv", "__pycache__", "clips", "raw_uploads", "*.mp4", ".env", "tests"]
    )
)

# Define shared persistent Volume for cross-container job tracking
volume = modal.Volume.from_name("clipz-shared-storage", create_if_missing=True)

# Define the Modal App
app = modal.App("clipz-stream")


def _ensure_bgutil_pot_server():
    """Start the local bgutil YouTube PO-Token HTTP server on 127.0.0.1:4416 inside the Modal container."""
    import socket, subprocess, time
    try:
        with socket.create_connection(("127.0.0.1", 4416), timeout=0.4):
            return True
    except OSError:
        pass
    server_dir = "/opt/bgutil-pot/server"
    nm_dir = os.path.join(server_dir, "node_modules")
    cwd = nm_dir if os.path.isdir(nm_dir) else server_dir
    entry = "../src/main.ts" if cwd == nm_dir else "src/main.ts"
    if not os.path.exists(os.path.join(server_dir, "src/main.ts")):
        return False
    try:
        subprocess.Popen(
            ["/usr/local/bin/deno", "run", "--allow-env", "--allow-net", "--allow-ffi=.", "--allow-read=.", entry, "-p", "4416"],
            cwd=cwd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        for _ in range(20):
            try:
                with socket.create_connection(("127.0.0.1", 4416), timeout=0.25):
                    return True
            except OSError:
                time.sleep(0.25)
    except Exception:
        pass
    return False


@app.function(
    image=image,
    secrets=[modal.Secret.from_name("clipz-secrets")],
    timeout=600,
    cpu=8.0,
    volumes={"/root/storage": volume}
)
@modal.asgi_app()
def fastapi_app():
    import sys
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    sys.path.insert(0, "/root/backend")
    _ensure_bgutil_pot_server()
    import main as main_mod
    main_mod.modal_volume = volume
    return main_mod.app
