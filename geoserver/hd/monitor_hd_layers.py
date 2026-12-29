"""
Monitoring des couches HD du geoserver sur Instatus.

Usage :
  python geoserver/hd/monitor_hd_layers.py
  python geoserver/hd/monitor_hd_layers.py --dry-run   # sans Instatus
"""
from geoserver.layers_monitoring import monitor_layers

if __name__ == "__main__":
    monitor_layers("Geoserver HD layers", "geoserver/hd/instatus-hd-datatest.json", "INSTATUS_HD_LAYER_PAGE_ID")
