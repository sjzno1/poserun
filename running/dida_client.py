"""China OpenAPI only. No redirects, retries, remote error bodies or URL logging."""
from base64 import b64encode
from http.client import HTTPSConnection, HTTPException
import json
import secrets
from urllib.parse import urlencode

AUTH = 'dida365.com'
API = 'api.dida365.com'
SCOPE = 'tasks:write'


class DidaError(Exception):
    pass


def post(host, path, body, headers, *, json_result=False):
    conn = HTTPSConnection(host, timeout=8)
    try:
        conn.request('POST', path, body=body, headers=headers)
        response = conn.getresponse()
        if response.status not in (200, 201, 204):
            raise DidaError()
        if json_result:
            return json.loads(response.read(65537))
    except (HTTPException, OSError, ValueError, UnicodeError):
        raise DidaError() from None
    finally:
        conn.close()


def exchange(client, secret, uri, code):
    basic = b64encode(f'{client}:{secret}'.encode()).decode()
    result = post(AUTH, '/oauth/token', urlencode(dict(grant_type='authorization_code',
                  scope=SCOPE, redirect_uri=uri, code=code)),
                  {'Authorization': 'Basic ' + basic, 'Content-Type': 'application/x-www-form-urlencoded'}, json_result=True)
    token = result.get('access_token') if isinstance(result, dict) else None
    if not isinstance(token, str) or not token.isascii() or not token.isprintable() or not token.strip():
        raise DidaError()
    return token


def revoke(token):
    boundary = secrets.token_hex(20)
    body = f'--{boundary}\r\nContent-Disposition: form-data; name="token"\r\n\r\n{token}\r\n--{boundary}--\r\n'
    post(API, '/oauth/revoke', body, {'Content-Type': 'multipart/form-data; boundary=' + boundary})


def create(token, payload):
    post(API, '/open/v1/task', json.dumps(payload).encode(),
         {'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'})
