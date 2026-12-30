"""Password reset links, by email or from the server's command line.

A link carries a signed token rather than a database row, so there is nothing
to migrate or clean up. The token holds the user's id and a fingerprint of the
password it was issued against: it stops working after an hour, or as soon as
the password changes, which also makes it single use.

Emailed links are built from APP_URL, never from the request. The Host header
is whatever the caller sends, so trusting it would let anyone email a real
user a link that hands their token to another site.
"""

import hashlib
import hmac
import logging
import threading
from email.mime.text import MIMEText

import click
from flask import current_app, flash, make_response, redirect, render_template, request, session, url_for
from itsdangerous import BadData, URLSafeTimedSerializer

from email_service import _get_smtp_config, _send_message, clean_header
from models import User, db
from security import (
    _rate_limiter, rate_limit, sanitize_string, validate_external_url, validate_password_strength,
)

logger = logging.getLogger(__name__)

LINK_LIFETIME_SECONDS = 3600
_EMAILS_PER_ACCOUNT_PER_HOUR = 3


def password_fingerprint(user):
    """A value that changes with the password and reveals nothing about it."""
    key = current_app.config['SECRET_KEY'].encode()
    return hmac.new(key, user.password_hash.encode(), hashlib.sha256).hexdigest()[:32]


def _serializer():
    return URLSafeTimedSerializer(current_app.config['SECRET_KEY'], salt='password-reset')


def make_reset_token(user):
    return _serializer().dumps([user.id, password_fingerprint(user)])


def user_for_reset_token(token):
    """Return the user a token is valid for, or None."""
    try:
        user_id, fingerprint = _serializer().loads(token, max_age=LINK_LIFETIME_SECONDS)
    except (BadData, TypeError, ValueError):
        return None
    user = db.session.get(User, user_id)
    if user is None or not hmac.compare_digest(fingerprint, password_fingerprint(user)):
        return None
    return user


def app_url():
    """The configured public address without a trailing slash, or ''."""
    try:
        return validate_external_url(current_app.config.get('APP_URL')).rstrip('/')
    except ValueError:
        logger.error('APP_URL is not a valid http(s) address, so password reset emails are off.')
        return ''


def reset_email_available():
    smtp = _get_smtp_config()
    return bool(app_url() and smtp['user'] and smtp['password'])


def _reset_link(user):
    # url_for needs a request or SERVER_NAME for a full address; the path alone needs neither.
    with current_app.test_request_context():
        return app_url() + url_for('reset_password', token=make_reset_token(user))


def _reset_message(user, link):
    msg = MIMEText(
        f'Hello {user.name},\n\n'
        'Someone asked to reset the password for your Wedding Organizer account. '
        'To choose a new one, open this link within an hour:\n\n'
        f'{link}\n\n'
        "If this wasn't you, ignore this email and your password stays the same.\n",
        'plain', 'utf-8',
    )
    msg['Subject'] = clean_header('Reset your Wedding Organizer password')
    msg['To'] = clean_header(user.email)
    return msg


def _send_in_background(msg):
    # Waiting for the mail server only when the account exists would tell the
    # visitor, through response time, which addresses are registered.
    threading.Thread(target=_send_message, args=(msg,), kwargs={'verify_server': True}, daemon=True).start()


def register_password_reset(app):
    """Add the two pages and the `flask reset-password` command."""

    @app.route('/forgot-password', methods=['GET', 'POST'])
    @rate_limit(max_requests=10, window_seconds=3600, methods=('POST',))
    def forgot_password():
        available = reset_email_available()
        if request.method == 'POST' and available:
            email = sanitize_string(request.form.get('email', ''), max_length=120).lower()
            user = User.query.filter_by(email=email).first()
            limited, _, _ = _rate_limiter.is_rate_limited(
                f'password-reset:{email}', _EMAILS_PER_ACCOUNT_PER_HOUR, 3600)
            if user is not None and not limited:
                _send_in_background(_reset_message(user, _reset_link(user)))
                logger.info('Password reset email requested for user %s', user.id)
            # The same answer either way, so this form can't be used to find accounts.
            flash('If that address has an account, a reset link is on its way. It works for one hour.', 'success')
            return redirect(url_for('login'))
        return render_template('auth/forgot_password.html', available=available)

    @app.route('/reset-password/<token>', methods=['GET', 'POST'])
    @rate_limit(max_requests=20, window_seconds=3600)
    def reset_password(token):
        user = user_for_reset_token(token)
        if user is None:
            return render_template('auth/reset_password.html', valid=False), 400

        if request.method == 'POST':
            password = request.form.get('new_password', '')
            valid, error = validate_password_strength(password)
            if valid and password != request.form.get('confirm_password', ''):
                valid, error = False, 'Passwords do not match.'
            if valid:
                user.set_password(password)
                db.session.commit()
                session.clear()
                logger.info('Password reset completed for user %s', user.id)
                flash('Password changed. You can log in with it now.', 'success')
                return redirect(url_for('login'))
            flash(error, 'error')

        response = make_response(render_template('auth/reset_password.html', valid=True))
        response.headers['Cache-Control'] = 'no-store'  # the address itself is a credential
        return response

    @app.cli.command('reset-password')
    @click.argument('email')
    def reset_password_command(email):
        """Print a one-hour password reset link for EMAIL."""
        user = User.query.filter_by(email=email.strip().lower()).first()
        if user is None:
            raise click.ClickException('No account uses that email address.')
        link = _reset_link(user)
        if not app_url():
            click.echo('Open this path on the address you use for the app, for example http://your-server:4345')
        click.echo(link)
        click.echo('It works once, within the next hour.')
