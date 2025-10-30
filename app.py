# app.py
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

# ---------------------
# Helpers
# ---------------------
EMAIL_RE = re.compile(r"^[^@]+@[^@]+\.[^@]+$")

def hash_password(password: str) -> bytes:
    """Hash and return bcrypt bytes."""
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt())

def check_password(password: str, hashed) -> bool:
    """Check password against stored hash. Accepts hashed as bytes or str."""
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
    """Find by username or email"""
    return users_col.find_one({"$or": [{"username": identifier}, {"email": identifier}]})

def create_user(email, username, full_name, password):
    """Create user after validating email/username uniqueness. Returns (ok, message)."""
    # basic validations
    if not email or not username or not password:
        return False, "Missing required fields"
    if not EMAIL_RE.match(email):
        return False, "Invalid email address"
    # check duplicates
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
    # remove user
    users_col.delete_one({"username": username})
    # find posts to delete media from cloud and metadata
    posts = list(posts_col.find({"owner": username}))
    for p in posts:
        public_id = p.get("cloud_public_id")
        if public_id:
            try:
                cloudinary.uploader.destroy(public_id, resource_type="video")
            except Exception:
                pass
    # delete posts and cleanup other references
    posts_col.delete_many({"owner": username})
    posts_col.update_many({}, {"$pull": {"likes": username, "comments": {"username": username}, "views_list": username}})

def upload_video_to_cloud(file_obj, resource_type="video"):
    # Cloudinary accepts an in-memory file-like object from Streamlit's uploader
    res = cloudinary.uploader.upload(file_obj, resource_type=resource_type)
    return res

def create_post(owner, caption, cloud_result):
    post = {
        "owner": owner,
        "caption": caption,
        "cloud_url": cloud_result.get("secure_url"),
        "cloud_public_id": cloud_result.get("public_id"),
        "likes": [],               # list of usernames
        "comments": [],            # list of dicts {id, username, text, time}
        "views": 0,
        "views_list": [],          # list of usernames who viewed (unique)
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

def mark_view(post_id, username):
    post = posts_col.find_one({"post_id": post_id})
    if not post:
        return
    if username not in post.get("views_list", []):
        posts_col.update_one({"post_id": post_id}, {"$inc": {"views": 1}, "$push": {"views_list": username}})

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

# ---------------------
# Session & UI helpers
# ---------------------
if "user" not in st.session_state:
    st.session_state.user = None  # store username when logged in

def login_flow_ui():
    st.subheader("Login")
    identifier = st.text_input("Email or Username", key="login_user")
    password = st.text_input("Password", type="password", key="login_password")

    if st.button("Login"):
        user = get_user_by_login(identifier)
        if user and check_password(password, user.get("password")):
            st.session_state.user = user["username"]
            st.success(f"Welcome back, {user['username']}!")
            st.rerun()
        else:
            st.error("Invalid username/email or password")

def register_flow_ui():
    st.subheader("Create account")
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
                st.rerun()
            else:
                st.error(msg)

def logout():
    st.session_state.user = None
    st.rerun()

# ---------------------
# Layout
# ---------------------
st.set_page_config(page_title="VidVerse", layout="wide")
st.sidebar.title("VidVerse")
if st.session_state.user:
    st.sidebar.write(f"Signed in as **{st.session_state.user}**")
else:
    st.sidebar.write("Not signed in")

menu = st.sidebar.radio("Menu", ["Home", "Upload", "Profile", "Login / Register", "About"])

# ---------------------
# Upload page
# ---------------------
if menu == "Upload":
    if not st.session_state.user:
        st.warning("You must login to upload videos")
        st.stop()
    st.header("Upload a video")
    caption = st.text_input("Caption and hashtags (eg. #fun #demo)")
    uploaded_file = st.file_uploader("Choose a video", type=["mp4", "mov", "avi", "mkv"])
    if uploaded_file:
        # preview
        st.video(uploaded_file)
    if st.button("Upload to Cloud") and uploaded_file:
        with st.spinner("Uploading..."):
            try:
                result = upload_video_to_cloud(uploaded_file, resource_type="video")
                create_post(st.session_state.user, caption, result)
                st.success("Uploaded and post created!")
                st.rerun()
            except Exception as e:
                st.error(f"Upload failed: {e}")

# ---------------------
# Home / Feed
# ---------------------
elif menu == "Home":
    st.header("Home — Feed")
    col1, col2 = st.columns([3, 1])
    with col1:
        # show posts newest first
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
            created = p.get("created_at", "")
            post_id = p.get("post_id")
            # Post header
            st.write(f"**{owner}** • {created}")
            # Video (remote URL)
            st.video(p.get("cloud_url"))
            st.write(caption)
            # Interaction row
            like_col, view_col, spacer, comment_col = st.columns([1,1,6,4])
            # Like button
            with like_col:
                user_likes = p.get("likes", [])
                is_liked = (st.session_state.user in user_likes) if st.session_state.user else False
                if st.button("❤️" if is_liked else "🤍", key=f"like_{post_id}"):
                    if not st.session_state.user:
                        st.warning("Please login to like")
                    else:
                        toggle_like(post_id, st.session_state.user)
                        st.rerun()
            # Views
            with view_col:
                st.write(f"👀 {p.get('views', 0)}")
            # Comments section
            with comment_col:
                st.write("Comments:")
                # show comments
                for c in p.get("comments", []):
                    st.write(f"- **{c['username']}**: {c['text']}  _{c['time']}_")
                    # delete comment button if this user is the commenter
                    if st.session_state.user == c['username']:
                        if st.button("Delete", key=f"delc_{c['id']}"):
                            delete_comment(post_id, c['id'], st.session_state.user)
                            st.rerun()
                # add comment
                if st.session_state.user:
                    new_comment = st.text_input("Add a comment...", key=f"comment_input_{post_id}")
                    if st.button("Post", key=f"postc_{post_id}") and new_comment.strip():
                        add_comment(post_id, st.session_state.user, new_comment.strip())
                        st.rerun()
                else:
                    st.text("Login to comment")

            # Mark view button
            if st.session_state.user:
                if st.button("Mark as viewed 👁️", key=f"view_{post_id}"):
                    mark_view(post_id, st.session_state.user)
                    st.rerun()
            else:
                st.info("Login to mark your view and interact")

            # If owner: show viewers list and stats + delete option
            if st.session_state.user == owner:
                viewers = p.get("views_list", [])
                st.write(f"Viewers ({len(viewers)}): {', '.join(viewers) if viewers else 'No viewers yet'}")
                if st.button("Delete this post", key=f"deletepost_{post_id}"):
                    delete_post(post_id, st.session_state.user)
                    st.success("Post deleted")
                    st.rerun()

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
# Profile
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
    # Edit bio
    new_bio = st.text_area("Edit bio", value=user.get("bio", ""), key="bio_input")
    if st.button("Save bio"):
        users_col.update_one({"username": username}, {"$set": {"bio": new_bio}})
        st.success("Bio updated")
        st.rerun()

    st.markdown("### Your posts")
    my_posts = list(posts_col.find({"owner": username}).sort("created_at", -1))
    if not my_posts:
        st.info("You have not uploaded any posts yet.")
    for p in my_posts:
        st.video(p.get("cloud_url"))
        st.write(p.get("caption", ""))
        st.write(f"Views: {p.get('views',0)}  Likes: {len(p.get('likes',[]))}  Comments: {len(p.get('comments',[]))}")
        if st.button("Delete", key=f"delete_my_{p['post_id']}"):
            delete_post(p['post_id'], username)
            st.success("Deleted")
            st.rerun()

    st.markdown("### Account actions")
    if st.button("Delete account permanently"):
        delete_user_and_data(username)
        st.session_state.user = None
        st.success("Account and associated data deleted")
        st.rerun()

# ---------------------
# Login / Register combined page
# ---------------------
elif menu == "Login / Register":
    st.header("Login or create an account")
    col1, col2 = st.columns(2)
    with col1:
        login_flow_ui()
        if st.session_state.user:
            if st.button("Logout"):
                logout()
    with col2:
        register_flow_ui()

# ---------------------
# About
# ---------------------
elif menu == "About":
    st.header("About VidVerse (Demo)")
    st.write("""
    VidVerse is a demo learning project: a miniature video sharing app built with Streamlit, Cloudinary, and MongoDB.
    Features: upload, feed, likes, comments, view tracking, profile, and account deletion.
    """)
    st.write("Deploy tips: push repository to GitHub and use Streamlit Cloud for free hosting.")

# Footer quick logout
if st.session_state.user:
    if st.sidebar.button("Logout"):
        logout()
