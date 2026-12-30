"""Compatibility entry points, namespaced by 3.4 installation."""
from shamela_mcp.config import ROOT
from shamela_mcp.credentials import local_token,read,write,forget
def ensure_local_bearer_token(rotate=False):return local_token(ROOT,rotate)
def get_tunnel_credentials():
    item=read(ROOT,'tunnel')
    return item['id'],item['key']
def save_tunnel_credentials(tunnel_id,key):write(ROOT,'tunnel',id=tunnel_id,key=key)
def delete_tunnel_credentials():forget(ROOT,'tunnel')

