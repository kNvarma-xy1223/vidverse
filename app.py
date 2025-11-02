# app.py
# VidVerse — Updated Streamlit app with separate Login / Register / Admin Login,
# descriptions, scoring (1-10), admin dashboard & settings, profile edit, mobile-friendly CSS.
#
# Requirements: streamlit, python-dotenv, cloudinary, pymongo, bcrypt, pytz
# Put your .env keys: CLOUD_NAME, API_KEY, API_SECRET, MONGO_URI, DB_NAME (optional)
#
# NOTE: For "fully watched" view count we require the user to click "Mark as watched (I watched fully)"
# because Streamlit cannot intercept native video playback events reliably.
#
import streamlit as st
from dotenv import load_dotenv
import os
import cloudinary
import cloudinary.uploader
from pymongo import MongoClient
import bcrypt
from datetime import datetime
import pytz
import uuid
import re
import base64

# ---------------------
# Load env and config
# ---------------------
load_dotenv()

CLOUD_NAME = os.getenv("CLOUD_NAME")
API_KEY = os.getenv("API_KEY")
API_SECRET = os.getenv("API_SECRET")
MONGO_URI = os.getenv("MONGO_URI")
DB_NAME = os.getenv("DB_NAME", "vidverse")

if not all([CLOUD_NAME, API_KEY, API_SECRET, MONGO_URI]):
    st.error("Missing .env configuration. Please fill CLOUD_NAME, API_KEY, API_SECRET, MONGO_URI")
    st.stop()

cloudinary.config(
    cloud_name=CLOUD_NAME,
    api_key=API_KEY,
    api_secret=API_SECRET,
    secure=True
)

# Connect to Mongo
client = MongoClient(MONGO_URI)
db = client[DB_NAME]
users_col = db["users"]
posts_col = db["posts"]
admin_col = db["admin"]

# Ensure admin exists (default credentials as requested)
DEFAULT_ADMIN_EMAIL = os.getenv("DEFAULT_ADMIN_EMAIL", "admin@gmail.com")
DEFAULT_ADMIN_PASSWORD = os.getenv("DEFAULT_ADMIN_PASSWORD", "admin@007")

def ensure_admin():
    adm = admin_col.find_one({"email": DEFAULT_ADMIN_EMAIL})
    if not adm:
        hashed = bcrypt.hashpw(DEFAULT_ADMIN_PASSWORD.encode("utf-8"), bcrypt.gensalt())
        admin_col.insert_one({"email": DEFAULT_ADMIN_EMAIL, "password": hashed, "created_at": now_iso()})
ensure_admin()

# ---------------------
# Helpers
# ---------------------
EMAIL_RE = re.compile(r"^[^@]+@[^@]+\.[^@]+$")

def hash_password(password: str) -> bytes:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt())

def check_password(password: str, hashed) -> bool:
    if hashed is None:
        return False
    if isinstance(hashed, str):
        hashed = hashed.encode("utf-8")
    return bcrypt.checkpw(password.encode("utf-8"), hashed)

def now_iso():
    return datetime.now(pytz.UTC).isoformat()

def get_user_by_username(username):
    return users_col.find_one({"username": username})

def get_user_by_email(email):
    return users_col.find_one({"email": email})

def get_user_by_login(identifier):
    return users_col.find_one({"$or": [{"username": identifier}, {"email": identifier}]})

def create_user(email, username, full_name, password):
    if not email or not username or not password:
        return False, "Missing required fields"
    if not EMAIL_RE.match(email):
        return False, "Invalid email address"
    existing = users_col.find_one({"$or": [{"username": username}, {"email": email}]})
    if existing:
        return False, "Username or email already exists"
    hashed = hash_password(password)
    users_col.insert_one({
        "email": email,
        "username": username,
        "full_name": full_name,
        "password": hashed,
        "bio": "",
        "profile_pic": "",
        "created_at": now_iso()
    })
    return True, "Created"

def delete_user_and_data(username):
    users_col.delete_one({"username": username})
    posts = list(posts_col.find({"owner": username}))
    for p in posts:
        public_id = p.get("cloud_public_id")
        if public_id:
            try:
                cloudinary.uploader.destroy(public_id, resource_type="video")
            except Exception:
                pass
    posts_col.delete_many({"owner": username})
    posts_col.update_many({}, {"$pull": {"likes": username, "comments": {"username": username},
                                        "views_list": {"username": username}, "scores": {"username": username},
                                        "viewer_notes": {"username": username}}})

def upload_to_cloud(file_obj, resource_type="video"):
    res = cloudinary.uploader.upload(file_obj, resource_type=resource_type)
    return res

def create_post(owner, caption, description, cloud_result):
    post = {
        "owner": owner,
        "caption": caption,
        "description": description,
        "cloud_url": cloud_result.get("secure_url"),
        "cloud_public_id": cloud_result.get("public_id"),
        "likes": [],               # list of usernames
        "comments": [],            # list of dicts {id, username, text, time}
        "views": 0,
        "views_list": [],          # list of dicts {username, time, watched_full (bool)}
        "viewer_notes": [],        # list of dicts {id, username, text, time}
        "scores": [],              # list of dicts {username, score}
        "created_at": now_iso(),
        "post_id": str(uuid.uuid4())
    }
    posts_col.insert_one(post)
    return post

def toggle_like(post_id, username):
    post = posts_col.find_one({"post_id": post_id})
    if not post:
        return
    likes = set(post.get("likes", []))
    if username in likes:
        likes.remove(username)
    else:
        likes.add(username)
    posts_col.update_one({"post_id": post_id}, {"$set": {"likes": list(likes)}})

def add_comment(post_id, username, text):
    comment = {"id": str(uuid.uuid4()), "username": username, "text": text, "time": now_iso()}
    posts_col.update_one({"post_id": post_id}, {"$push": {"comments": comment}})
    return comment

def delete_comment(post_id, comment_id, username):
    posts_col.update_one({"post_id": post_id}, {"$pull": {"comments": {"id": comment_id, "username": username}}})

def add_viewer_note(post_id, username, text):
    note = {"id": str(uuid.uuid4()), "username": username, "text": text, "time": now_iso()}
    posts_col.update_one({"post_id": post_id}, {"$push": {"viewer_notes": note}})
    return note

def add_score(post_id, username, score:int):
    # replace existing score by user or add new
    post = posts_col.find_one({"post_id": post_id})
    if not post:
        return
    scores = [s for s in post.get("scores", []) if s.get("username") != username]
    scores.append({"username": username, "score": int(score)})
    posts_col.update_one({"post_id": post_id}, {"$set": {"scores": scores}})

def mark_view(post_id, username, watched_full:bool=True, duration_seconds: int = None):
    post = posts_col.find_one({"post_id": post_id})
    if not post:
        return
    for v in post.get("views_list", []):
        if v.get("username") == username:
            return
    view_obj = {"username": username, "time": now_iso(), "watched_full": bool(watched_full)}
    if duration_seconds is not None:
        view_obj["duration_seconds"] = int(duration_seconds)
    posts_col.update_one({"post_id": post_id}, {"$inc": {"views": 1}, "$push": {"views_list": view_obj}})

def delete_post(post_id, username):
    post = posts_col.find_one({"post_id": post_id, "owner": username})
    if not post:
        return False
    public_id = post.get("cloud_public_id")
    if public_id:
        try:
            cloudinary.uploader.destroy(public_id, resource_type="video")
        except Exception:
            pass
    posts_col.delete_one({"post_id": post_id})
    return True

def admin_delete_post(post_id):
    post = posts_col.find_one({"post_id": post_id})
    if not post:
        return False
    public_id = post.get("cloud_public_id")
    if public_id:
        try:
            cloudinary.uploader.destroy(public_id, resource_type="video")
        except Exception:
            pass
    posts_col.delete_one({"post_id": post_id})
    return True

# ---------------------
# Session & UI helpers
# ---------------------
if "user" not in st.session_state:
    st.session_state.user = None  # store username when logged in
if "admin_logged_in" not in st.session_state:
    st.session_state.admin_logged_in = False
if "admin_email" not in st.session_state:
    st.session_state.admin_email = None

# Mobile-friendly / instagram-like CSS
APP_CSS = """
<style>
/* Simple mobile-friendly card + styling */
body { background-color: #fafafa; }
.stApp { max-width: 900px; margin: auto; padding: 8px; }
.post-card { background: #fff; border: 1px solid #e6e6e6; border-radius: 12px; padding: 8px; margin-bottom: 12px; }
.post-header { display: flex; align-items: center; gap: 8px; }
.post-owner { font-weight: 600; }
.small-muted { color: #707070; font-size: 12px; }
.interact-row { display:flex; gap:8px; align-items:center; margin-top:8px; }
@media (max-width: 600px) {
  .stApp { padding: 4px; }
  .post-card { padding: 6px; border-radius: 8px; }
}
</style>
"""

st.set_page_config(page_title="VidVerse", layout="centered")
st.markdown(APP_CSS, unsafe_allow_html=True)

# ---------------------
# Top navigation (separate pages for Login, Register, Admin Login)
# ---------------------
st.sidebar.title("VidVerse")
if st.session_state.user:
    st.sidebar.write(f"Signed in as **{st.session_state.user}**")
else:
    st.sidebar.write("Not signed in")

menu = st.sidebar.radio("Menu", ["Home", "Upload", "Profile", "Login", "Register", "Admin Login", "About"])

# ---------------------
# Login page (user)
# ---------------------
def login_ui():
    st.header("Login")
    identifier = st.text_input("Email or Username", key="login_user")
    password = st.text_input("Password", type="password", key="login_password")
    if st.button("Login"):
        user = get_user_by_login(identifier)
        if user and check_password(password, user.get("password")):
            st.session_state.user = user["username"]
            st.success(f"Welcome back, {user['username']}!")
            st.experimental_rerun()
        else:
            st.error("Invalid username/email or password")

# ---------------------
# Register UI
# ---------------------
def register_ui():
    st.header("Create account")
    email = st.text_input("Email", key="reg_email")
    full_name = st.text_input("Full name", key="reg_fullname")
    username = st.text_input("Username", key="reg_username")
    password = st.text_input("Password", type="password", key="reg_password")
    if st.button("Register"):
        if not email or not username or not password:
            st.warning("Please fill all required fields")
        else:
            ok, msg = create_user(email, username, full_name, password)
            if ok:
                st.success("Account created successfully. Please login.")
                st.experimental_rerun()
            else:
                st.error(msg)

# ---------------------
# Admin login UI
# ---------------------
def admin_login_ui():
    st.header("Admin Login")
    email = st.text_input("Admin email", key="admin_email_input")
    password = st.text_input("Admin password", key="admin_pass_input", type="password")
    if st.button("Admin Login"):
        adm = admin_col.find_one({"email": email})
        if adm and check_password(password, adm.get("password")):
            st.session_state.admin_logged_in = True
            st.session_state.admin_email = email
            st.success("Admin logged in")
            st.experimental_rerun()
        else:
            st.error("Invalid admin credentials")

def admin_settings_ui():
    st.subheader("Admin Settings")
    st.write(f"Logged in as: **{st.session_state.admin_email}**")
    col1, col2 = st.columns(2)
    with col1:
        new_email = st.text_input("Change admin email", key="admin_new_email")
    with col2:
        new_pass = st.text_input("Change admin password", type="password", key="admin_new_pass")
    if st.button("Update Admin Credentials"):
        adm = admin_col.find_one({"email": st.session_state.admin_email})
        if adm:
            update = {}
            if new_email:
                update["email"] = new_email
            if new_pass:
                update["password"] = bcrypt.hashpw(new_pass.encode("utf-8"), bcrypt.gensalt())
            if update:
                admin_col.update_one({"_id": adm["_id"]}, {"$set": update})
                st.success("Admin credentials updated. Please login again.")
                st.session_state.admin_logged_in = False
                st.session_state.admin_email = None
                st.experimental_rerun()

def admin_dashboard_ui():
    st.header("Admin Dashboard — All Videos")
    posts = list(posts_col.find().sort("created_at", -1))
    if not posts:
        st.info("No posts yet")
        return
    for p in posts:
        st.markdown("---")
        st.markdown(f"""
        <div class="post-card">
            <div class="post-header">
                <div class="post-owner">{p.get("owner")}</div>
                <div class="small-muted">• {p.get("created_at")}</div>
            </div>
        """, unsafe_allow_html=True)
        st.video(p.get("cloud_url"))
        st.markdown(f"<div style='padding:6px'>{p.get('caption','')}<br><small class='small-muted'>{p.get('description','')}</small></div>", unsafe_allow_html=True)
        # insights
        views = p.get("views", 0)
        likes = len(p.get("likes", []))
        comments = len(p.get("comments", []))
        scores = p.get("scores", [])
        total_scores = sum([s.get("score", 0) for s in scores])
        avg_score = (total_scores / len(scores)) if scores else 0
        st.write(f"Views: {views}  • Likes: {likes}  • Comments: {comments}  • Scores total: {total_scores}  • Avg score: {avg_score:.2f}")
        if st.button("View Insights", key=f"admin_insight_{p.get('post_id')}"):
            st.write("**Viewers**")
            viewers = p.get("views_list", [])
            if not viewers:
                st.write("No viewers yet")
            else:
                for v in viewers:
                    dur = v.get("duration_seconds", "n/a")
                    st.write(f"- {v.get('username')} • at {v.get('time')} • full: {v.get('watched_full')} • duration_seconds: {dur}")
            st.write("**Comments**")
            for c in p.get("comments", []):
                st.write(f"- {c.get('username')}: {c.get('text')} ({c.get('time')})")
            st.write("**Scores**")
            for s in p.get("scores", []):
                st.write(f"- {s.get('username')}: {s.get('score')}")
            st.write("**Viewer notes**")
            for n in p.get("viewer_notes", []):
                st.write(f"- {n.get('username')}: {n.get('text')} ({n.get('time')})")
        if st.button("Delete (admin)", key=f"admin_delete_{p.get('post_id')}"):
            admin_delete_post(p.get("post_id"))
            st.success("Deleted")
            st.experimental_rerun()
        st.markdown("</div>", unsafe_allow_html=True)

# ---------------------
# Page: Upload
# ---------------------
if menu == "Upload":
    st.header("Upload a video")
    if not st.session_state.user:
        st.warning("You must login to upload videos")
        st.stop()
    caption = st.text_input("Caption and hashtags (eg. #fun #demo)", key="upload_caption")
    description = st.text_area("Description (displayed below video)", key="upload_description")
    uploaded_file = st.file_uploader("Choose a video", type=["mp4", "mov", "avi", "mkv"], key="upload_file")
    if uploaded_file:
        st.video(uploaded_file)
    if st.button("Upload to Cloud") and uploaded_file:
        with st.spinner("Uploading..."):
            try:
                result = upload_to_cloud(uploaded_file, resource_type="video")
                create_post(st.session_state.user, caption, description, result)
                st.success("Uploaded and post created!")
                st.experimental_rerun()
            except Exception as e:
                st.error(f"Upload failed: {e}")

# ---------------------
# Home / Feed
# ---------------------
elif menu == "Home":
    st.header("Home — Feed")
    col1, col2 = st.columns([3, 1])
    with col1:
        try:
            posts = list(posts_col.find().sort("created_at", -1))
        except Exception as e:
            st.error(f"Could not load posts: {e}")
            posts = []
        if not posts:
            st.info("No posts yet — upload your first video!")
        for p in posts:
            st.markdown("---")
            owner = p["owner"]
            caption = p.get("caption", "")
            description = p.get("description", "")
            created = p.get("created_at", "")
            post_id = p.get("post_id")
            st.markdown(f"<div class='post-card'>", unsafe_allow_html=True)
            st.write(f"**{owner}** • {created}")
            st.video(p.get("cloud_url"))
            st.write(caption)
            st.markdown(f"<small class='small-muted'>{description}</small>", unsafe_allow_html=True)
            like_col, view_col, spacer, comment_col = st.columns([1,1,6,4])
            with like_col:
                user_likes = p.get("likes", [])
                is_liked = (st.session_state.user in user_likes) if st.session_state.user else False
                if st.button("❤️" if is_liked else "🤍", key=f"like_{post_id}"):
                    if not st.session_state.user:
                        st.warning("Please login to like")
                    else:
                        toggle_like(post_id, st.session_state.user)
                        st.experimental_rerun()
            with view_col:
                st.write(f"👀 {p.get('views', 0)}")
            with comment_col:
                st.write("Comments:")
                for c in p.get("comments", []):
                    st.write(f"- **{c['username']}**: {c['text']}  _{c['time']}_")
                    if st.session_state.user == c['username']:
                        if st.button("Delete", key=f"delc_{c['id']}"):
                            delete_comment(post_id, c['id'], st.session_state.user)
                            st.experimental_rerun()
                if st.session_state.user:
                    new_comment = st.text_input("Add a comment...", key=f"comment_input_{post_id}")
                    if st.button("Post", key=f"postc_{post_id}") and new_comment.strip():
                        add_comment(post_id, st.session_state.user, new_comment.strip())
                        st.experimental_rerun()
                else:
                    st.text("Login to comment")
            # scoring
            if st.session_state.user:
                scores = {s['username']: s['score'] for s in p.get("scores", [])}
                current_score = scores.get(st.session_state.user)
                st.write("Score this video (1-10):")
                score_val = st.slider("Rate", min_value=1, max_value=10, value=current_score or 5, key=f"score_slider_{post_id}")
                if st.button("Submit score", key=f"submit_score_{post_id}"):
                    add_score(post_id, st.session_state.user, score_val)
                    st.success("Score submitted")
                    st.experimental_rerun()
            else:
                st.text("Login to score")
            # viewer notes (description by viewers)
            if st.session_state.user:
                note = st.text_input("Add a note about the video (visible to uploader & admin)", key=f"note_input_{post_id}")
                if st.button("Add note", key=f"add_note_{post_id}") and note.strip():
                    add_viewer_note(post_id, st.session_state.user, note.strip())
                    st.experimental_rerun()
            # mark viewed (must click to increment)
            if st.session_state.user:
                if st.button("Mark as watched (I watched fully)", key=f"view_{post_id}"):
                    mark_view(post_id, st.session_state.user, watched_full=True)
                    st.success("Marked as viewed")
                    st.experimental_rerun()
            else:
                st.info("Login to mark your view and interact")
            # owner tools
            if st.session_state.user == owner:
                viewers = p.get("views_list", [])
                st.write(f"Viewers ({len(viewers)}): {', '.join([v['username'] for v in viewers]) if viewers else 'No viewers yet'}")
                if st.button("Delete this post", key=f"deletepost_{post_id}"):
                    delete_post(post_id, st.session_state.user)
                    st.success("Post deleted")
                    st.experimental_rerun()
            st.markdown("</div>", unsafe_allow_html=True)

    with col2:
        st.subheader("Top creators")
        pipeline = [
            {"$unwind": {"path": "$likes", "preserveNullAndEmptyArrays": True}},
            {"$group": {"_id": "$owner", "posts": {"$sum": 1}, "likes": {"$sum": {"$cond": [{"$ifNull": ["$likes", False]}, 1, 0]}}}},
            {"$sort": {"likes": -1, "posts": -1}},
            {"$limit": 10}
        ]
        try:
            top = list(posts_col.aggregate(pipeline))
            for t in top:
                st.write(f"- **{t['_id']}** — posts: {t['posts']}  likes: {t['likes']}")
        except Exception:
            owners = posts_col.distinct("owner")
            for o in owners:
                count = posts_col.count_documents({"owner": o})
                st.write(f"- {o} ({count} posts)")

# ---------------------
# Profile page
# ---------------------
elif menu == "Profile":
    st.header("Profile")
    if not st.session_state.user:
        st.warning("Please login to view profile")
        st.stop()
    username = st.session_state.user
    user = get_user_by_username(username)
    st.subheader(f"{user.get('full_name', username)} (@{username})")
    st.write("Email:", user.get("email", ""))
    st.write("Bio:", user.get("bio", ""))
    col1, col2 = st.columns([2,4])
    with col1:
        pic = user.get("profile_pic")
        if pic:
            st.image(pic, width=120)
        upload_pic = st.file_uploader("Update profile picture", type=["png","jpg","jpeg"], key="profile_pic_upl")
        if upload_pic:
            with st.spinner("Uploading profile picture..."):
                try:
                    res = upload_to_cloud(upload_pic, resource_type="image")
                    users_col.update_one({"username": username}, {"$set": {"profile_pic": res.get("secure_url")}})
                    st.success("Profile picture updated")
                    st.experimental_rerun()
                except Exception as e:
                    st.error(f"Upload failed: {e}")
    with col2:
        new_bio = st.text_area("Edit bio", value=user.get("bio", ""), key="bio_input")
        new_name = st.text_input("Full name", value=user.get("full_name", ""), key="name_input")
        if st.button("Save profile"):
            users_col.update_one({"username": username}, {"$set": {"bio": new_bio, "full_name": new_name}})
            st.success("Profile updated")
            st.experimental_rerun()
    st.markdown("### Your posts")
    my_posts = list(posts_col.find({"owner": username}).sort("created_at", -1))
    if not my_posts:
        st.info("You have not uploaded any posts yet.")
    for p in my_posts:
        st.markdown("---")
        st.video(p.get("cloud_url"))
        st.write(p.get("caption", ""))
        st.write(f"Description: {p.get('description','')}")
        st.write(f"Views: {p.get('views',0)}  Likes: {len(p.get('likes',[]))}  Comments: {len(p.get('comments',[]))}")
        if st.button("Delete", key=f"delete_my_{p['post_id']}"):
            delete_post(p['post_id'], username)
            st.success("Deleted")
            st.experimental_rerun()
    st.markdown("### Account settings")
    st.write("Change password")
    old_pw = st.text_input("Old password", type="password", key="oldpw")
    new_pw = st.text_input("New password", type="password", key="newpw")
    if st.button("Update password"):
        if not check_password(old_pw, user.get("password")):
            st.error("Old password incorrect")
        else:
            users_col.update_one({"username": username}, {"$set": {"password": bcrypt.hashpw(new_pw.encode("utf-8"), bcrypt.gensalt())}})
            st.success("Password updated")
    if st.button("Delete account permanently"):
        delete_user_and_data(username)
        st.session_state.user = None
        st.success("Account and associated data deleted")
        st.experimental_rerun()

# ---------------------
# Login / Register pages
# ---------------------
elif menu == "Login":
    login_ui()
    if st.session_state.user:
        if st.button("Logout"):
            st.session_state.user = None
            st.experimental_rerun()

elif menu == "Register":
    register_ui()

# ---------------------
# Admin Login & Dashboard
# ---------------------
elif menu == "Admin Login":
    if not st.session_state.admin_logged_in:
        admin_login_ui()
    else:
        st.sidebar.write(f"Admin: **{st.session_state.admin_email}**")
        admin_page = st.sidebar.radio("Admin menu", ["Dashboard", "Settings", "Logout"])
        if admin_page == "Dashboard":
            admin_dashboard_ui()
        elif admin_page == "Settings":
            admin_settings_ui()
        elif admin_page == "Logout":
            st.session_state.admin_logged_in = False
            st.session_state.admin_email = None
            st.experimental_rerun()

# ---------------------
# About
# ---------------------
elif menu == "About":
    st.header("About VidVerse (Demo)")
    st.write("""
    VidVerse is a demo learning project: a miniature video sharing app built with Streamlit, Cloudinary, and MongoDB.
    Features:
    - Upload, feed, likes, comments
    - View tracking (requires user to mark as watched for full-view count)
    - Viewer notes (per-user descriptions), scoring 1-10
    - Profile edit (bio, name, picture), change password, delete account
    - Admin section with dashboard, insights, delete, and settings
    """)
    st.write("Deploy tips: push repository to GitHub and use Streamlit Cloud for hosting.")

# Footer quick logout
if st.session_state.user:
    if st.sidebar.button("Logout (user)"):
        st.session_state.user = None
        st.experimental_rerun()
