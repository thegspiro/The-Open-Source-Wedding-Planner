from flask import g


def test_default_csp_blocks_external_images(app, client):
    csp = client.get("/login").headers["Content-Security-Policy"]
    assert "img-src 'self' data:;" in csp


def test_flag_allows_https_images(app):
    with app.test_request_context("/"):
        g.allow_external_images = True
        resp = app.process_response(app.make_response("ok"))
        assert "img-src 'self' data: https:;" in resp.headers["Content-Security-Policy"]
