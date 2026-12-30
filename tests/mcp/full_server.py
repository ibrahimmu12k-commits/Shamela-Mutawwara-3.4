from wire import *
from shamela_mcp_server import build_mcp_server,Policy
s,e=build_mcp_server(D,policy=Policy(personal=True,chunks=True))
try:s.run(transport='stdio')
finally:e.close()

