"""Shamela read-only MCP entry point. Python 3.12 only."""
import argparse,logging,sys
from pathlib import Path
from shamela_mcp.tools import LibraryServer
from shamela_mcp.engine import ShamelaReadOnlyEngine
from shamela_mcp.access_policy import Policy

def build_mcp_server(shamela_home,host='127.0.0.1',port=18755,policy=None):
    if host!='127.0.0.1':raise ValueError('LOOPBACK_REQUIRED')
    server=LibraryServer(shamela_home,policy)
    return server,server.engine

def main():
    logging.disable(logging.CRITICAL)
    parser=argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument('--shamela-home',type=Path,default=Path(__file__).resolve().parents[2])
    parser.add_argument('--transport',choices=['stdio','http'],default='stdio')
    parser.add_argument('--port',type=int,default=18755)
    parser.add_argument('--stream',action='store_true')
    parser.add_argument('--channel',choices=['local','tunnel'],default='local')
    args=parser.parse_args()
    if not 1<=args.port<=65535:parser.error('INVALID_PORT')
    from shamela_mcp.config import policy_for
    policy=policy_for(args.shamela_home.resolve(),args.channel)
    server,engine=build_mcp_server(args.shamela_home.resolve(),policy=policy)
    try:
        if args.transport=='stdio':server.run(transport='stdio')
        else:
            from shamela_mcp.http_transport import serve
            from shamela_mcp.credentials import local_token
            serve(server,args.port,local_token(engine.home),args.stream)
    finally:engine.close()

if __name__=='__main__':main()

