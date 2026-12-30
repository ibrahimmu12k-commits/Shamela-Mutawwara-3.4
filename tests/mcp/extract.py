from wire import *
old=(D/'mcp-baseline/original/ext_runtime/src/shamela_mcp_server.py').read_text('utf8').splitlines(True)
def lines(a,b):return ''.join(old[a-1:b])
target=SRC/'shamela_mcp/engine.py'
target.write_text("""import os,threading,jpype
from pathlib import Path
from typing import Any
from contextlib import contextmanager
from .security import read_db,local,check,Fault
from .readiness import BookReadinessResolver
"""+lines(109,129)+"""
        self.bridge=self.db_dir/'abl/bridge.db'
        self.resolver=BookReadinessResolver(self)
        self.warming=False
    def book_db(self,bid):
        return read_db(self.home,self._book_db_path(bid),'page','id page part')
    def layers(self):
        return read_db(self.home,self.ext_db,'layer1_sources','book_uid shamela_book_id sync_state')
"""+lines(144,170)+lines(175,226).split('            FSDirectory =')[0]+"""
            for kind in ('page','title'):
                try:self.refresh(kind)
                except Exception:
                    self.release(kind)
                    if kind=='page':raise Fault('INDEX_MISSING') from None
    def release(self,kind):
        for name,fn in [('_'+kind+'_reader','decRef'),('_'+kind+'_dir_java','close')]:
            obj=getattr(self,name)
            setattr(self,name,None)
            if obj is not None:getattr(obj,fn)()
    def refresh(self,kind):
        path=local(self.home,getattr(self,'store_'+kind+'_dir'))
        if not path.is_dir():
            self.release(kind)
            check(kind!='page','INDEX_MISSING')
            return
        R=jpype.JClass('org.apache.lucene.index.DirectoryReader')
        reader=getattr(self,'_'+kind+'_reader')
        if reader is None:
            directory=jpype.JClass('org.apache.lucene.store.FSDirectory').open(jpype.JClass('java.nio.file.Paths').get(str(path)))
            try:new=R.open(directory)
            except BaseException:
                directory.close();raise
            setattr(self,'_'+kind+'_dir_java',directory)
        else:
            new=R.openIfChanged(reader)
        if new is not None:
            setattr(self,'_'+kind+'_reader',new)
            if reader is not None:reader.decRef()
    @contextmanager
    def snapshot(self):
        owned=[]
        try:
            with self._jvm_lock:
                self.warming=True
                try:self._ensure_jvm()
                finally:self.warming=False
                pair=self._page_reader,self._title_reader
                for r in pair:
                    if r is not None:r.incRef();owned.append(r)
            yield pair
        finally:
            for r in reversed(owned):r.decRef()
"""+lines(249,262)+lines(264,284)+lines(613,630),'utf8')
compile(target.read_text('utf8'),str(target),'exec')

