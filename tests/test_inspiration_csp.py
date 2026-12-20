from flask import g


def test_default_csp_blocks_external_images(app, client):
    csp = client.get("/login").headers["Content-Security-Policy"]
    assert "img-src 'self' data:;" in csp


def test_flag_allows_https_images(app):
    with app.test_request_context("/"):
        g.allow_external_images = True
        resp = app.process_response(app.make_response("ok"))
        assert "img-src 'self' data: https:;" in resp.headers["Content-Security-Policy"]


def test_public_rsvp_page_keeps_strict_csp_and_shows_no_ideas(app, client, populated_wedding):
    from models import Wedding, db
    with app.app_context():
        wedding = db.session.get(Wedding, populated_wedding["wedding_id"])
        wedding.rsvp_enabled = True
        wedding.rsvp_token = "inspiration-rsvp-token"
        db.session.commit()
    resp = client.get("/rsvp/inspiration-rsvp-token")
    assert resp.status_code == 200
    csp = resp.headers["Content-Security-Policy"]
    assert "img-src 'self' data:;" in csp
    assert "https:" not in csp.split("img-src", 1)[1].split(";", 1)[0]
    body = resp.get_data(as_text=True)
    for title in ("Grandparents portrait", "Wild meadow bouquet"):
        assert title not in body
