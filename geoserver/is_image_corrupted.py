import re

import cv2
import numpy as np
import pytesseract
import requests
from PIL import Image

from geoserver.secure_link import sign_geoserver_url

CONNECT_TIMEOUT_S, READ_TIMEOUT_S = 10, 60


def find_image_error(url):
    """Raison pour laquelle l'image demandee au geoserver est incorrecte, None si elle est bonne."""
    try:
        response = requests.get(sign_geoserver_url(url), timeout=(CONNECT_TIMEOUT_S, READ_TIMEOUT_S))
    except requests.exceptions.RequestException as e:
        return f"geoserver injoignable ({type(e).__name__})"
    if response.status_code != 200:
        return f"HTTP {response.status_code}"
    # le geoserver renvoie ses erreurs WMS en XML avec un statut 200
    if not response.headers.get("Content-Type", "").startswith("image"):
        text = re.sub(r"<[^>]*>", " ", response.text)
        return f"erreur WMS : {' '.join(text.split())[:300]}"
    if not response.content:
        return "image vide"
    image = cv2.imdecode(np.frombuffer(response.content, dtype=np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        return "image illisible"
    if is_img_blank_or_black(image):
        return "image blanche ou noire"
    if image_contains_failed_text(image):
        return "image contenant un message d'erreur"
    return None


def is_server_returning_incorrect_image(url):
    error = find_image_error(url)
    if error:
        print(error)
    return error is not None


def is_img_blank_or_black(img):
    if img is None:
        return True
    if np.all(img == 0) or np.all(img == 255):
        return True
    return None

def image_contains_failed_text(img):
    failed_keywords = ("failed", "wmts")

    # Si image PIL
    if isinstance(img, Image.Image):
        gray = img.convert("L")
    # Si image OpenCV (numpy array)
    elif isinstance(img, np.ndarray):
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    else:
        # Format d'image non supporté
        return True

    custom_config = r'--oem 3 --psm 6'
    try_text = pytesseract.image_to_string(gray, config=custom_config)
    txt_norm = try_text.lower()
    return any(k in txt_norm for k in failed_keywords)
