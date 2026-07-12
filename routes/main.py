from __future__ import annotations

from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required, logout_user
from sqlalchemy import func, or_
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from werkzeug.security import check_password_hash, generate_password_hash

import google_drive
from models import ADMIN_USERNAMES, Founder, Movie, Poster, User, db_session
from security import validate_email, validate_password, validate_username
from uploads import (
    ALLOWED_IMAGE_EXTENSIONS_ALL,
    ALLOWED_IMAGE_MIMES_ALL,
    StagedUpload,
    UploadError,
    stage_upload,
)


main_bp = Blueprint("main", __name__)


@main_bp.route("/")
def home():
    posters = (
        db_session.query(Poster)
        .order_by(Poster.updated_at.desc(), Poster.id.desc())
        .limit(6)
        .all()
    )
    movies = (
        db_session.query(Movie)
        .order_by(Movie.updated_at.desc(), Movie.id.desc())
        .limit(8)
        .all()
    )
    hero_movies = movies[:3]
    hero_posters = posters[:3] if not hero_movies else []
    return render_template(
        "home.html",
        posters=posters,
        movies=movies,
        hero_movies=hero_movies,
        hero_posters=hero_posters,
    )


@main_bp.route("/dashboard")
@login_required
def dashboard():
    poster_count = (
        db_session.query(func.count(Poster.id))
        .filter(Poster.user_id == current_user.id)
        .scalar()
    )
    movie_count = (
        db_session.query(func.count(Movie.id))
        .filter(Movie.user_id == current_user.id)
        .scalar()
    )
    latest_posters = (
        db_session.query(Poster)
        .filter(Poster.user_id == current_user.id)
        .order_by(Poster.updated_at.desc())
        .limit(3)
        .all()
    )
    latest_movies = (
        db_session.query(Movie)
        .filter(Movie.user_id == current_user.id)
        .order_by(Movie.updated_at.desc())
        .limit(3)
        .all()
    )
    return render_template(
        "dashboard/index.html",
        poster_count=poster_count,
        movie_count=movie_count,
        latest_posters=latest_posters,
        latest_movies=latest_movies,
    )


@main_bp.route("/dashboard/profile", methods=["GET", "POST"])
@login_required
def profile():
    values = {"username": current_user.username, "email": current_user.email}
    errors: list[str] = []

    if request.method == "POST":
        username = request.form.get("username", "").strip()
        email = request.form.get("email", "").strip().lower()
        current_password = request.form.get("current_password", "")
        new_password = request.form.get("new_password", "")
        confirm_password = request.form.get("confirm_password", "")
        values = {"username": username, "email": email}

        for validator_error in (validate_username(username), validate_email(email)):
            if validator_error:
                errors.append(validator_error)

        duplicate_user = (
            db_session.query(User)
            .filter(
                User.id != current_user.id,
                or_(
                    func.lower(User.username) == username.lower(),
                    func.lower(User.email) == email,
                ),
            )
            .first()
        )
        if duplicate_user:
            if duplicate_user.username.lower() == username.lower():
                errors.append("Username is already in use.")
            if duplicate_user.email.lower() == email:
                errors.append("Email is already in use.")

        if not errors:
            if username.lower() in {name.lower() for name in ADMIN_USERNAMES}:
                errors.append("This username is reserved.")
            if email.lower() in {"codeupperank@gmail.com", "siuladzpro@gmail.com"}:
                errors.append("This email is reserved.")
            if current_user.username in ADMIN_USERNAMES:
                if username != current_user.username:
                    errors.append("The admin account username cannot be changed.")
                if email != current_user.email:
                    errors.append("The admin account email cannot be changed.")

        changing_password = bool(current_password or new_password or confirm_password)
        if changing_password:
            if not check_password_hash(current_user.password_hash, current_password):
                errors.append("Current password is incorrect.")
            password_error = validate_password(new_password)
            if password_error:
                errors.append(password_error)
            if new_password != confirm_password:
                errors.append("New password confirmation does not match.")

        if not errors:
            current_user.username = username
            current_user.email = email
            if changing_password:
                current_user.password_hash = generate_password_hash(new_password)
            try:
                db_session.commit()
            except IntegrityError:
                db_session.rollback()
                errors.append("Username or email is already in use.")
            else:
                flash("Profile updated.", "success")
                return redirect(url_for("main.profile"))

    return render_template("dashboard/profile.html", errors=errors, values=values)


@main_bp.route("/dashboard/account/delete", methods=["POST"])
@login_required
def delete_account():
    if current_user.username in ADMIN_USERNAMES:
        abort(403)

    try:
        db_session.delete(current_user)
        db_session.commit()
    except SQLAlchemyError:
        db_session.rollback()
        flash("Your account could not be deleted. Please try again.", "error")
        return redirect(url_for("main.profile"))

    logout_user()
    flash("Your account has been deleted.", "success")
    return redirect(url_for("main.home"))


@main_bp.route("/dashboard/google-oauth/authorize")
@login_required
def google_drive_oauth_authorize():
    if not current_user.is_admin_role:
        abort(403)

    redirect_uri = url_for("main.google_drive_oauth_callback", _external=True)
    try:
        authorization_url = google_drive.get_oauth_authorization_url(redirect_uri)
    except google_drive.DriveError as exc:
        current_app.logger.exception("Google OAuth authorize route failed")
        if current_app.debug:
            raise
        flash(str(exc), "error")
        return redirect(url_for("main.dashboard"))

    return redirect(authorization_url)


@main_bp.route("/dashboard/google-oauth/callback")
@login_required
def google_drive_oauth_callback():
    if not current_user.is_admin_role:
        abort(403)

    error = request.args.get("error")
    if error:
        flash(f"Google OAuth error: {error}", "error")
        return redirect(url_for("main.dashboard"))

    code = request.args.get("code")
    if not code:
        flash("Google OAuth authorization code is missing.", "error")
        return redirect(url_for("main.dashboard"))

    redirect_uri = url_for("main.google_drive_oauth_callback", _external=True)
    try:
        google_drive.exchange_authorization_code(code, redirect_uri)
    except google_drive.DriveError as exc:
        current_app.logger.exception("Google OAuth callback failed")
        if current_app.debug:
            raise
        flash(str(exc), "error")
        return redirect(url_for("main.dashboard"))

    flash("Google Drive authorization completed. Refresh token saved.", "success")
    return redirect(url_for("main.dashboard"))


@main_bp.route("/dashboard/users")
@login_required
def users():
    if not current_user.is_admin_role:
        abort(403)

    users = db_session.query(User).order_by(User.username).all()
    return render_template("dashboard/users.html", users=users)


@main_bp.route("/dashboard/users/<int:user_id>/ban", methods=["POST"])
@login_required
def ban_user(user_id: int):
    if not current_user.is_admin_role:
        abort(403)
    if current_user.id == user_id:
        abort(403)

    user = db_session.get(User, user_id)
    if user is None:
        abort(404)
    if user.is_admin_role:
        abort(403)

    user.is_active = False
    try:
        db_session.commit()
    except SQLAlchemyError:
        db_session.rollback()
        flash("Unable to ban the selected user.", "error")
        return redirect(url_for("main.users"))

    flash("User has been banned.", "success")
    return redirect(url_for("main.users"))


@main_bp.route("/dashboard/users/<int:user_id>/delete", methods=["POST"])
@login_required
def delete_user(user_id: int):
    if not current_user.is_admin_role:
        abort(403)
    if current_user.id == user_id:
        abort(403)

    user = db_session.get(User, user_id)
    if user is None:
        abort(404)
    if user.is_admin_role:
        abort(403)

    try:
        db_session.delete(user)
        db_session.commit()
    except SQLAlchemyError:
        db_session.rollback()
        flash("Unable to delete the selected user.", "error")
        return redirect(url_for("main.users"))

    flash("User account deleted.", "success")
    return redirect(url_for("main.users"))


@main_bp.route("/dashboard/founders")
@login_required
def founders():
    if not current_user.is_admin_role:
        abort(403)

    founders = db_session.query(Founder).order_by(Founder.id).all()
    return render_template("dashboard/founders.html", founders=founders)


@main_bp.route("/dashboard/founders/<int:founder_id>", methods=["POST"])
@login_required
def update_founder(founder_id: int):
    if not current_user.is_admin_role:
        abort(403)

    founder = db_session.get(Founder, founder_id)
    if founder is None:
        abort(404)

    bio = request.form.get("bio", "").strip()
    if not bio:
        flash("Founder description cannot be empty.", "error")
        return redirect(url_for("main.founders"))

    image_file = request.files.get("image")
    staged_image: StagedUpload | None = None
    new_image_id: str | None = None
    old_filename = founder.image_filename

    if image_file and image_file.filename:
        try:
            staged_image = stage_upload(
                image_file,
                allowed_extensions=ALLOWED_IMAGE_EXTENSIONS_ALL,
                allowed_mimes=ALLOWED_IMAGE_MIMES_ALL,
                max_bytes=current_app.config["MAX_IMAGE_BYTES"],
                label="Founder avatar",
                temp_dir=current_app.config.get("UPLOAD_TMP_DIR"),
            )
            new_image_id = google_drive.upload_poster(
                current_app.config["GOOGLE_SERVICE_ACCOUNT"],
                staged_image.temp_path,
                staged_image.mime_type,
                current_app.config["GOOGLE_DRIVE_POSTERS_FOLDER_ID"],
                staged_image.original_name,
            )
            founder.image_filename = new_image_id
            founder.image_original_name = staged_image.original_name
            founder.image_size = staged_image.size
        except UploadError as exc:
            flash(str(exc), "error")
            return redirect(url_for("main.founders"))
        except google_drive.DriveError as exc:
            current_app.logger.exception("Founder avatar upload failed")
            flash(str(exc), "error")
            return redirect(url_for("main.founders"))
        finally:
            if staged_image and staged_image.temp_path.exists():
                staged_image.temp_path.unlink(missing_ok=True)

    founder.bio = bio
    try:
        db_session.commit()
    except SQLAlchemyError:
        db_session.rollback()
        if new_image_id and google_drive.is_drive_file_id(new_image_id):
            google_drive.delete_file(current_app.config["GOOGLE_SERVICE_ACCOUNT"], new_image_id)
        flash("Founder information could not be updated.", "error")
        return redirect(url_for("main.founders"))

    if new_image_id and old_filename and google_drive.is_drive_file_id(old_filename):
        google_drive.delete_file(current_app.config["GOOGLE_SERVICE_ACCOUNT"], old_filename)

    flash("Founder profile updated.", "success")
    return redirect(url_for("main.founders"))


@main_bp.route("/posters/<int:poster_id>")
def poster_detail(poster_id: int):
    poster = db_session.get(Poster, poster_id)
    if poster is None:
        abort(404)
    return render_template("posters/detail.html", poster=poster)


@main_bp.route("/movies/<int:movie_id>/watch")
@login_required
def watch_movie(movie_id: int):
    movie = db_session.get(Movie, movie_id)
    if movie is None:
        abort(404)
    return render_template("movies/watch.html", movie=movie)
