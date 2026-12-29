"""
Monitoring des couches LD du geoserver sur Instatus.

Usage :
  python geoserver/ld/monitor_ld_layers.py
  python geoserver/ld/monitor_ld_layers.py --dry-run   # sans Instatus
"""
from geoserver.layers_monitoring import monitor_layers

if __name__ == "__main__":
    monitor_layers("Geoserver LD layers", "geoserver/ld/instatus-ld-datatest.json", "INSTATUS_LD_LAYER_PAGE_ID")
