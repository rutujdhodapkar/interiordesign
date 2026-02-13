from flask import Flask, render_template, request, jsonify, redirect, url_for, flash
from werkzeug.exceptions import BadRequest
import requests, os, uuid, base64, json, time
from datetime import datetime, timedelta
from flask_login import LoginManager, UserMixin, login_user, login_required, logout_user, current_user
from werkzeug.security import generate_password_hash, check_password_hash

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

app = Flask(
    __name__,
    template_folder=os.path.join(BASE_DIR, "templates"),
    static_folder=os.path.join(BASE_DIR, "static")
)
app.secret_key = 'super-secret-key-replace-in-prod' # Replace with environment variable
app.config["REMEMBER_COOKIE_DURATION"] = timedelta(days=30)

login_manager = LoginManager()
login_manager.init_app(app)
login_manager.login_view = 'login'

USERS_FILE = os.path.join(BASE_DIR, "users.json")

class User(UserMixin):
    def __init__(self, username):
        self.id = username
        self.username = username

@login_manager.user_loader
def load_user(username):
    users = load_users()
    for u in users:
        if u['username'] == username:
            return User(username)
    return None

def load_users():
    if not os.path.exists(USERS_FILE):
        return []
    with open(USERS_FILE, 'r') as f:
        try:
            return json.load(f)
        except json.JSONDecodeError:
            return []

def save_users(users):
    with open(USERS_FILE, 'w') as f:
        json.dump(users, f, indent=2)


API_KEY = "ddc-a4f-5d489223ebb84c0387b2c7e3cb01a751"
IMAGE_EDIT_MODEL = "provider-4/imagen-4"
IMAGE_GEN_MODEL = "provider-4/imagen-4"
IMAGE_GEN_MODEL_V2 = "provider-4/imagen-4"
BASE_API_URL = "https://api.a4f.co/v1/images"

OUTPUT_DIR = os.path.join(app.static_folder, "generated")
PROJECTS_DIR = os.path.join(BASE_DIR, "projects")
os.makedirs(OUTPUT_DIR, exist_ok=True)
os.makedirs(PROJECTS_DIR, exist_ok=True)


def get_user_projects_dir(username):
    safe_username = "".join(c for c in username if c.isalnum() or c in ("-", "_"))
    user_dir = os.path.join(PROJECTS_DIR, safe_username)
    os.makedirs(user_dir, exist_ok=True)
    return user_dir


# ================= PROMPT BUILDER =================
def build_prompt(data):
    room_type = data.get("type", "Living Room")
    styles = data.get("styles", [])
    colors = data.get("colors", [])
    furniture = data.get("furniture", [])
    dims = data.get("dimensions", {})
    source_image = data.get("image")
    house_dims = data.get("house_dimensions", {})
    
    dimensions_text = ""
    if dims.get("w") and dims.get("l"):
        dimensions_text = f"Room size: {dims.get('w')}x{dims.get('l')} ft"
        if dims.get("h"):
            dimensions_text += f", Height: {dims.get('h')} ft"
    
    house_context = ""
    if house_dims and house_dims.get("w") and house_dims.get("l"):
         house_context = f". Overall House: {house_dims.get('w')}x{house_dims.get('l')} ft"

    no_text_clause = "Ensure no text, captions, logos, or watermarks appear in the image."
    
    style_str = ', '.join(styles) if styles else 'Modern'
    color_str = ', '.join(colors) if colors else 'Neutral'
    furn_str = ', '.join(furniture) if furniture else 'Standard furnishing'

    if source_image:
        # Restyling
        prompt = (
            f"Redesign this {room_type} with a {style_str} style. "
            f"Color palette: {color_str}. "
            f"Furniture: {furn_str}. "
            f"{dimensions_text}{house_context}. "
            "Keep the exact architectural structure, window placement, and perspective of the original image. "
            "Update only materials, colors, and furniture. "
            "Photorealistic, 8k, architectural photography. "
            f"{no_text_clause}"
        )
    else:
        # Generation
        prompt = (
            f"A photorealistic {room_type} interior. "
            f"Style: {style_str}. "
            f"Colors: {color_str}. "
            f"Furniture: {furn_str}. "
            f"{dimensions_text}{house_context}. "
            "High-quality architectural render, cinematic lighting, 8k. "
            f"{no_text_clause}"
        )
            
    return prompt.strip()


def build_floorplan_prompt(floors, house_dimensions=None):
    if not floors:
        base_prompt = "Create a clean, top-down 2D floor plan on a white background. No rooms provided."
        if house_dimensions:
            return (
                f"{base_prompt} Overall house dimensions: {house_dimensions}. "
                "Use thin black lines and clear room boundaries. Only include room labels if rooms are specified."
            )
        return base_prompt

    floor_lines = []
    for floor in floors:
        rooms = floor.get("rooms", [])
        room_descriptions = []
        for room in rooms:
            dims = room.get("dimensions", {})
            dims_text = ""
            if dims.get("w") and dims.get("l"):
                dims_text = f"{dims.get('w')}x{dims.get('l')} ft"
                if dims.get("h"):
                    dims_text += f" height {dims.get('h')} ft"
            room_descriptions.append(
                f"{room.get('type', 'Room')} ({room.get('name', 'Unnamed')})"
                + (f" size {dims_text}" if dims_text else "")
            )
        floor_lines.append(
            f"{floor.get('name', 'Floor')}: " + (", ".join(room_descriptions) if room_descriptions else "No rooms")
        )

    prompt = (
        "Create a crisp 2D architectural floor plan with labels for each room. "
        "Use thin black lines on a white background, top-down view, clean typography, and clear room boundaries. "
        "No extra text, captions, or watermarks beyond room labels. "
    )
    if house_dimensions:
        prompt += f"Overall house dimensions: {house_dimensions}. "
    prompt += "Include all floors and rooms listed below:\n" + "\n".join(floor_lines)
    return prompt


def build_exterior_prompt(data):
    style = data.get("style", "Modern")
    palette = ", ".join(data.get("colors", [])) or "Neutral palette"
    theme = data.get("theme", "Contemporary")
    accents = ", ".join(data.get("accents", [])) or "Subtle accents"
    floors = data.get("floors", [])
    house_dimensions = data.get("house_dimensions")
    house_dimensions_text = None
    if isinstance(house_dimensions, dict):
        width = house_dimensions.get("w")
        length = house_dimensions.get("l")
        height = house_dimensions.get("h")
        if width and length:
            house_dimensions_text = f"{width}x{length} ft"
            if height:
                house_dimensions_text += f" height {height} ft"
    floor_lines = []
    for floor in floors:
        rooms = floor.get("rooms", [])
        room_list = []
        for room in rooms:
            room_list.append(room.get("type", "Room"))
        if room_list:
            floor_lines.append(f"{floor.get('name', 'Floor')}: " + ", ".join(room_list))
    return (
        "Generate a photorealistic exterior view of a house. "
        f"Style: {style}. Theme: {theme}. "
        f"Color palette: {palette}. Accent details: {accents}. "
        + (f"Overall house dimensions: {house_dimensions_text}. " if house_dimensions_text else "")
        + ("Program summary: " + " | ".join(floor_lines) + ". " if floor_lines else "")
        + "Show a full facade with realistic lighting, landscaping, and materials. "
        "No text, captions, logos, or watermarks."
    )


# ================= IMAGE GENERATION =================
def generate_image(prompt, image_input_b64=None):
    if not API_KEY:
        raise Exception("Missing A4F API key. Set A4F_API_KEY in the environment.")
    headers = {
        "Authorization": f"Bearer {API_KEY}",
        "Content-Type": "application/json"
    }

    # Decide endpoint and model
    if image_input_b64:
        url = f"{BASE_API_URL}/edits"
        model = IMAGE_EDIT_MODEL
    else:
        url = f"{BASE_API_URL}/generations"
        model = IMAGE_GEN_MODEL

    # Prepare payload
    payload = {
        "model": model,
        "prompt": prompt,
        "size": "1024x1024",
        "response_format": "b64_json"
    }
    
    if image_input_b64:
        if "," in image_input_b64:
            image_input_b64 = image_input_b64.split(",")[1]
        payload["image"] = image_input_b64
        payload["strength"] = 0.4 

    print(f"DEBUG: Attempting image generation with model {model}...")
    
    try:
        # Initial Request
        res = requests.post(url, json=payload, headers=headers)
        
        # Immediate retry for specific parameter errors if 400
        if res.status_code == 400:
            error_body = res.text
            print(f"DEBUG: 400 Error. Body: {error_body}")
            if "strength" in payload:
                print("DEBUG: Retrying without 'strength'...")
                del payload["strength"]
                res = requests.post(url, json=payload, headers=headers)
            if res.status_code != 200 and payload.get("response_format") == "b64_json":
                print("DEBUG: Retrying with response_format 'url'...")
                payload["response_format"] = "url"
                res = requests.post(url, json=payload, headers=headers)
            if res.status_code != 200 and "size" in payload:
                print("DEBUG: Retrying without 'size'...")
                del payload["size"]
                res = requests.post(url, json=payload, headers=headers)

        # Global Fallback: if it's still not 200, try Imagen-1 or Imagen-4 fallback
        if res.status_code != 200:
            print(f"DEBUG: Primary attempt failed ({res.status_code}). Falling back to alternative model...")
            fallback_model = IMAGE_GEN_MODEL_V2 if model == IMAGE_GEN_MODEL else IMAGE_GEN_MODEL
            fallback_payload = {
                "model": fallback_model,
                "prompt": prompt,
                "size": "1024x1024",
                "response_format": "b64_json"
            }
            res = requests.post(f"{BASE_API_URL}/generations", json=fallback_payload, headers=headers)

        if res.status_code != 200:
            raise Exception(f"API Error ({res.status_code}): {res.text}")

        try:
            return process_response(res)
        except Exception as e:
            print(f"DEBUG: Response parsing failed: {str(e)}")
            fallback_model = IMAGE_GEN_MODEL_V2 if model == IMAGE_GEN_MODEL else IMAGE_GEN_MODEL
            fallback_payload = {
                "model": fallback_model,
                "prompt": prompt,
                "size": "1024x1024",
                "response_format": "b64_json"
            }
            fallback_res = requests.post(f"{BASE_API_URL}/generations", json=fallback_payload, headers=headers)
            if fallback_res.status_code != 200:
                raise Exception(f"API Error ({fallback_res.status_code}): {fallback_res.text}")
            return process_response(fallback_res)
        
    except Exception as e:
        print(f"DEBUG: Critical Error in generate_image: {str(e)}")
        raise e

def process_response(res):
    try:
        data = res.json()
    except ValueError as exc:
        body_preview = (res.text or "")[:500]
        raise Exception(
            "Image API returned a non-JSON response. "
            f"Status: {res.status_code}, body preview: {body_preview}"
        ) from exc
    if "error" in data:
        raise Exception(f"API Error: {data['error']}")
    if "data" not in data or not data["data"]:
        raise Exception(f"Invalid API response structure: {data}")

    first_item = data["data"][0]
    img_b64 = first_item.get("b64_json")
    if img_b64:
        img_bytes = base64.b64decode(img_b64)
    elif first_item.get("url"):
        image_res = requests.get(first_item["url"], timeout=30)
        if image_res.status_code != 200:
            raise Exception(f"Failed to download image: {image_res.status_code}")
        img_bytes = image_res.content
    else:
        raise Exception(f"Unsupported image response: {first_item}")

    filename = f"{uuid.uuid4().hex}.png"
    path = os.path.join(OUTPUT_DIR, filename)

    with open(path, "wb") as f:
        f.write(img_bytes)

    return f"/static/generated/{filename}"


def get_json_payload():
    """Safely parse JSON payload and return a dictionary."""
    try:
        data = request.get_json(silent=False)
    except BadRequest:
        raise ValueError("Invalid JSON in request body")

    if not isinstance(data, dict):
        raise ValueError("Request body must be a JSON object")
    return data


# ================= ROUTES =================
@app.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("index"))
    if request.method == "POST":
        username = request.form.get("username")
        password = request.form.get("password")
        remember = request.form.get("remember") == "on"
        users = load_users()
        user_data = next((u for u in users if u["username"] == username), None)
        
        if user_data and check_password_hash(user_data["password"], password):
            user_obj = User(username)
            login_user(user_obj, remember=remember)
            return redirect(url_for("index"))
        else:
            return redirect(url_for("login", error="Invalid username or password"))
            
    return render_template("logorsign.html")

@app.route("/signup", methods=["GET", "POST"])
def signup():
    if request.method == "POST":
        username = request.form.get("username")
        email = request.form.get("email")
        first = request.form.get("first")
        last = request.form.get("last", "")
        password = request.form.get("password")
        age = request.form.get("age", "")
        role = request.form.get("role", "")
        
        users = load_users()
        if any(u["username"] == username for u in users):
            return redirect(url_for("signup", error="Username already exists"))
            
        new_user = {
            "username": username,
            "email": email, # In reality email should be encrypted if users.json suggests it, but for now we follow simple storage or stay consistent
            "first": first,
            "last": last,
            "password": generate_password_hash(password),
            "age": age,
            "role": role,
            "created_at": datetime.now().isoformat()
        }
        users.append(new_user)
        save_users(users)
        
        user_obj = User(username)
        login_user(user_obj)
        return redirect(url_for("index"))
        
    return render_template("signup.html")

@app.route("/logout")
@login_required
def logout():
    response = redirect(url_for("login"))
    logout_user()
    response.delete_cookie("remember_token")
    return response

@app.route("/")
@login_required
def index():
    return render_template("chat.html")


@app.route("/generate", methods=["POST"])
@login_required
def generate():
    try:
        data = get_json_payload()
        prompt = build_prompt(data)
        image_url = generate_image(prompt, data.get("image"))

        return jsonify({
            "image_url": image_url,
            "prompt_used": prompt
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 400


@app.route("/generate_floorplan", methods=["POST"])
@login_required
def generate_floorplan():
    try:
        data = get_json_payload()
        floors = data.get("floors", [])
        reference_image = data.get("reference_image")
        house_dimensions = data.get("house_dimensions")
        house_dimensions_text = None
        if isinstance(house_dimensions, dict):
            width = house_dimensions.get("w")
            length = house_dimensions.get("l")
            height = house_dimensions.get("h")
            if width and length:
                house_dimensions_text = f"{width}x{length} ft"
                if height:
                    house_dimensions_text += f" height {height} ft"
        prompt = build_floorplan_prompt(floors, house_dimensions_text)
        image_url = generate_image(prompt, reference_image)
        return jsonify({"image_url": image_url, "prompt_used": prompt})
    except Exception as e:
        return jsonify({"error": str(e)}), 400


@app.route("/generate_exterior", methods=["POST"])
@login_required
def generate_exterior():
    try:
        data = get_json_payload()
        prompt = build_exterior_prompt(data)
        image_url = generate_image(prompt)
        return jsonify({"image_url": image_url, "prompt_used": prompt})
    except Exception as e:
        return jsonify({"error": str(e)}), 400


@app.route("/save_project", methods=["POST"])
@login_required
def save_project():
    try:
        data = get_json_payload()
        project_name = data.get("name", "Untitled Project")
        floors = data.get("floors", [])
        filename = data.get("filename") # Check if we have an existing filename
        user_dir = get_user_projects_dir(current_user.username)
        
        if not filename:
            # Create a unique filename with timestamp if new
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            project_id = str(uuid.uuid4())[:8]
            # Replace spaces and special characters in name for the filename
            safe_name = "".join([c if c.isalnum() else "_" for c in project_name])
            filename = f"{safe_name}_{ts}_{project_id}.json"
        
        project_state = {
            "name": project_name,
            "timestamp": datetime.now().isoformat(),
            "floors": floors
        }
        
        filepath = os.path.join(user_dir, filename)
        with open(filepath, "w") as f:
            json.dump(project_state, f)
            
        return jsonify({"status": "success", "filename": filename})
    except Exception as e:
        return jsonify({"error": str(e)}), 400


@app.route("/history", methods=["GET"])
@login_required
def get_history():
    projects = []
    try:
        user_dir = get_user_projects_dir(current_user.username)
        for filename in os.listdir(user_dir):
            if filename.endswith(".json"):
                filepath = os.path.join(user_dir, filename)
                with open(filepath, "r") as f:
                    meta = json.load(f)
                    projects.append({
                        "filename": filename,
                        "name": meta.get("name", "Untitled"),
                        "timestamp": meta.get("timestamp")
                    })
        
        # Sort by latest first
        projects.sort(key=lambda x: x["timestamp"], reverse=True)
        return jsonify(projects)
    except Exception as e:
        return jsonify({"error": str(e)}), 400


@app.route("/load_project/<filename>", methods=["GET"])
@login_required
def load_project(filename):
    try:
        user_dir = get_user_projects_dir(current_user.username)
        safe_filename = os.path.basename(filename)
        filepath = os.path.join(user_dir, safe_filename)
        if not os.path.exists(filepath):
            return jsonify({"error": "Project not found"}), 404
            
        with open(filepath, "r") as f:
            data = json.load(f)
        return jsonify(data)
    except Exception as e:
        return jsonify({"error": str(e)}), 400


if __name__ == "__main__":
    app.run(debug=True, use_reloader=False)
