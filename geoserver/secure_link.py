"""
Signature des requetes vers le geoserver.

Le geoserver n'est accessible que par https://geoserver.birdia.fr, dont le nginx exige un token secure_link :
  secure_link_md5 "$secure_link_expires$uri <secret>"   (meme calcul que SecureLinkTokenGenerator dans geodata)
"""
import base64
import hashlib
import os
import sys
import time
from urllib.parse import urlsplit

GEOSERVER_WMS_URL = os.environ.get("GEOSERVER_WMS_URL") or "https://geoserver.birdia.fr/geoserver/cite/wms"
TOKEN_TTL_S = 300


def sign_geoserver_url(url):
    """URL vers GEOSERVER_WMS_URL avec les memes parametres WMS que url, plus token et expires."""
    secret = os.environ.get("GEOSERVER_SECURE_LINK_SECRET", "").strip()
    if not secret:
        # sans secret tout repond 403 : mieux vaut arreter le job que signaler de fausses pannes sur Instatus
        raise SystemExit("GEOSERVER_SECURE_LINK_SECRET is missing, geoserver requests can not be signed")
    expires = int(time.time()) + TOKEN_TTL_S
    digest = hashlib.md5(f"{expires}{urlsplit(GEOSERVER_WMS_URL).path} {secret}".encode()).digest()
    token = base64.urlsafe_b64encode(digest).decode().rstrip("=")
    return f"{GEOSERVER_WMS_URL}?{urlsplit(url).query}&token={token}&expires={expires}"


def exit_if_signature_refused(errors):
    """Tout refuse par nginx : c'est le secret du monitoring qui est en cause, pas les couches."""
    if errors and all(error in ("HTTP 403", "HTTP 410") for error in errors):
        sys.exit("Every request was refused by nginx : check GEOSERVER_SECURE_LINK_SECRET. Instatus is not updated")
