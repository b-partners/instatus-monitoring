"""Monitoring des couches du geoserver : un composant Instatus par couche (utilise par hd/ et ld/)."""
import time
from urllib.parse import parse_qsl, urlencode

from components_monitoring import monitor_components
from geoserver.is_image_corrupted import find_image_error
from geoserver.secure_link import exit_if_signature_refused

RETRY_DELAY_S = 5
# Meme decalage hors de la grille XYZ que le monitoring general et geodata : une bbox alignee peut etre servie par le
# cache de tuiles (GeoWebCache) alors que la source est en panne.
GRID_MISALIGNMENT_RATIO = 0.1


def off_grid_url(url):
    base, query = url.split("?", 1)
    params = dict(parse_qsl(query))
    minx, miny, maxx, maxy = map(float, params["bbox"].split(","))
    dx, dy = (maxx - minx) * GRID_MISALIGNMENT_RATIO, (maxy - miny) * GRID_MISALIGNMENT_RATIO
    params["bbox"] = ",".join(repr(v) for v in (minx + dx, miny + dy, maxx + dx, maxy + dy))
    return f"{base}?{urlencode(params)}"


def find_layer_error(layer):
    url = off_grid_url(layer["url"])
    error = find_image_error(url)
    if error:
        # une erreur passagere ne doit pas ouvrir un incident
        time.sleep(RETRY_DELAY_S)
        error = find_image_error(url)
    return error


def layer_texts(layer):
    name = layer["layer"]
    return f"Layer unavailable: {name}", f"Layer {name} is not returning valid image", f"Layer {name} is currently available"


def monitor_layers(name, dataset_path, page_id_env):
    monitor_components(name, dataset_path, page_id_env, find_layer_error, layer_texts, exit_if_signature_refused)
