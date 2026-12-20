import modal
import os

# Define the container image with all necessary OS packages and Python libraries
# AND copy the local backend files inside the container directly
image = (
    modal.Image.debian_slim(python_version="3.11")
    .apt_install("ffmpeg", "curl", "unzip", "git")
    # Deno is the JavaScript runtime yt-dlp needs to solve YouTube challenges when using a proxy.
    .run_commands("curl -fsSL https://deno.land/install.sh | DENO_INSTALL=/usr/local sh")
    .pip_install(
        "groq",
        "openai",
        "supabase",
        "yt-dlp[default]",
        "fastapi",
        "uvicorn",
        "pydantic",
        "python-dotenv",
        "requests",
        "aiohttp",
        "python-multipart",
        "opencv-python-headless",
        "youtube-transcript-api",
        "boto3"
    )
    .env({
        "BUILD_ID": "20261220_v24",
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


# Cost guard (Modal bills per physical core-second, so 8 cores x every request adds up fast):
#  - cpu 4 / 4 GiB is plenty for ffmpeg + OpenCV at "superfast" preset
#  - concurrent lets status polls share one container instead of each starting a new one
#  - max_containers is a hard ceiling on how much a traffic spike can spend
@app.function(
    image=image,
    secrets=[modal.Secret.from_name("clipz-secrets")],
    timeout=600,
    cpu=4.0,
    memory=4096,
    max_containers=4,
    volumes={"/root/storage": volume}
)
@modal.concurrent(max_inputs=32)
@modal.asgi_app()
def fastapi_app():
    import sys
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    sys.path.insert(0, "/root/backend")
    import main as main_mod
    main_mod.modal_volume = volume
    return main_mod.app
