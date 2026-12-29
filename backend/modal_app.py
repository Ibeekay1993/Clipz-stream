import modal
import os

# Define the container image with all necessary OS packages and Python libraries
# AND copy the local backend files inside the container directly
image = (
    modal.Image.debian_slim(python_version="3.11")
    .apt_install(
        "ffmpeg",
        "fonts-dejavu-core",
        "curl",
        "unzip",
        "git",
        "build-essential",
        "libcairo2-dev",
        "libjpeg-dev",
        "libpango1.0-dev",
        "libgif-dev",
    )
    # Deno is the JavaScript runtime yt-dlp needs for YouTube EJS challenges & bgutil PO token generation.
    .run_commands("curl -fsSL https://deno.land/install.sh | DENO_INSTALL=/usr/local sh")
    .pip_install(
        "groq",
        "openai",
        "supabase",
        "yt-dlp[default,curl-cffi]",
        "bgutil-ytdlp-pot-provider",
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
    # Optional self-hosted bgutil PO-Token HTTP server (listens on 127.0.0.1:4416 when launched)
    .run_commands(
        "git clone --single-branch --branch 2.0.2 https://github.com/Brainicism/bgutil-ytdlp-pot-provider.git /opt/bgutil-ytdlp-pot-provider "
        "&& cd /opt/bgutil-ytdlp-pot-provider/server "
        "&& /usr/local/bin/deno install --allow-scripts=npm:@swc/core,npm:canvas --frozen || true"
    )
    # Bake OpenCV Res10 SSD face detector (20x more reliable than 2001 Haar cascades on hats, sunglasses & profiles)
    .run_commands(
        "mkdir -p /opt/clipz_models "
        "&& curl -fsSL -o /opt/clipz_models/deploy.prototxt https://raw.githubusercontent.com/opencv/opencv/master/samples/dnn/face_detector/deploy.prototxt "
        "&& curl -fsSL -o /opt/clipz_models/res10_300x300_ssd_iter_140000_fp16.caffemodel https://raw.githubusercontent.com/opencv/opencv_3rdparty/dnn_samples_face_detector_20180205_fp16/res10_300x300_ssd_iter_140000_fp16.caffemodel "
        "|| true"
    )
    .env({
        "BUILD_ID": "20261229_v38",
        "MODAL_IS_REMOTE": "1",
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
    """Launch local bgutil PO-Token HTTP provider on 127.0.0.1:4416 asynchronously on cold start."""
    if (os.getenv("ENABLE_BGUTIL_POT", "1") or "").strip() == "0":
        return
    import socket
    import subprocess
    import threading

    try:
        with socket.create_connection(("127.0.0.1", 4416), timeout=0.15):
            return
    except OSError:
        pass

    server_dir = "/opt/bgutil-ytdlp-pot-provider/server"
    deno_bin = "/usr/local/bin/deno"
    main_ts = os.path.join(server_dir, "src", "main.ts")
    if not (os.path.exists(deno_bin) and os.path.exists(main_ts)):
        return

    def _spawn():
        try:
            subprocess.Popen(
                [deno_bin, "run", "--allow-env", "--allow-net", "--allow-ffi=.", "--allow-read=.", "src/main.ts"],
                cwd=server_dir,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except Exception:
            pass

    threading.Thread(target=_spawn, daemon=True).start()


@app.function(
    image=image,
    secrets=[modal.Secret.from_name("clipz-secrets")],
    timeout=300,
    cpu=4.0,
    memory=4096,
    max_containers=6,
    volumes={"/root/storage": volume},
)
def render_clip_modal_worker(spec: dict) -> dict:
    """Dedicated 4-vCPU container worker so multi-clip jobs render simultaneously with full encoding speed & sharpness."""
    import sys
    os.environ["BUILD_ID"] = "20261229_v38"
    os.environ["MODAL_IS_REMOTE"] = "1"
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    sys.path.insert(0, "/root/backend")
    import main as main_mod
    main_mod.modal_volume = volume
    try:
        volume.reload()
    except Exception:
        pass
    return main_mod.execute_single_render_worker_spec(spec)


# Cost guard (Modal bills per physical core-second, so 8 cores x every request adds up fast):
#  - cpu 4 / 4 GiB is plenty for ffmpeg + OpenCV at "veryfast" preset
#  - concurrent lets status polls share one container instead of each starting a new one
#  - max_containers is a hard ceiling on how much a traffic spike can spend
@app.function(
    image=image,
    secrets=[modal.Secret.from_name("clipz-secrets")],
    timeout=600,
    scaledown_window=180,
    cpu=4.0,
    memory=4096,
    max_containers=4,
    volumes={"/root/storage": volume}
)
@modal.concurrent(max_inputs=32)
@modal.asgi_app()
def fastapi_app():
    import sys
    os.environ["BUILD_ID"] = "20261229_v38"
    os.environ["MODAL_IS_REMOTE"] = "1"
    _ensure_bgutil_pot_server()
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    sys.path.insert(0, "/root/backend")
    import main as main_mod
    import social_publish as social_mod
    main_mod.modal_volume = volume
    main_mod.modal_render_worker_fn = render_clip_modal_worker
    social_mod.set_modal_volume(volume)
    return main_mod.app


@app.function(
    image=image,
    secrets=[modal.Secret.from_name("clipz-secrets")],
    timeout=300,
    volumes={"/root/storage": volume},
    schedule=modal.Period(minutes=15),
)
def scheduled_publish_dispatcher():
    import sys
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    sys.path.insert(0, "/root/backend")
    import social_publish as social_mod
    social_mod.set_modal_volume(volume)
    social_mod.process_due_scheduled_posts()
