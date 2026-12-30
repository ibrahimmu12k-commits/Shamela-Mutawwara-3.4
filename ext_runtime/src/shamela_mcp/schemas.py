from typing import Annotated,Literal,Generic,TypeVar
from pydantic import BaseModel,Field,ConfigDict,field_validator
class Model(BaseModel):
    model_config=ConfigDict(extra='forbid',strict=True)
ID=Annotated[int,Field(ge=1,le=2147483647)]
Limit=Annotated[int,Field(ge=1,le=100)]
Token=Annotated[str,Field(max_length=2048,min_length=1)]
IDs=Annotated[list[ID],Field(max_length=256,min_length=1)]
class Book(Model):
    book_id:ID
class Page(Book):
    page_id:ID
class Verify(Page):
    recompute:bool=False
class Window(Page):
    before_pages:int=Field(1,ge=0,le=5)
    after_pages:int=Field(1,ge=0,le=5)
class Chunk(Book):
    start_page_id:ID=1
    chunk_pages:int=Field(10,ge=1,le=30)
    cursor:Token|None=None
class Batch(Model):
    limit:Limit=20
    cursor:Token|None=None
class Toc(Book,Batch):limit:Limit=100
class Filter(Batch):
    query:str=Field('',max_length=2048)
    limit:Limit=50
class Authors(Filter):
    death_year_from:ID|None=None
    death_year_to:ID|None=None
    only_with_ready_books:bool=True
class Books(Filter):
    category_id:ID|None=None
    author_id:ID|None=None
    only_ready:bool=True
    only_custom_added:bool=False
class Scope(Batch):
    book_ids:IDs|None=None
    category_ids:IDs|None=None
    snippet_chars:int=Field(260,ge=1,le=1200)
class Exact(Scope):
    phrase:Token
    mode:Literal['normalized_phrase','strict_characters']='normalized_phrase'
    strict_characters:bool=False
class Query(Model):query:Token
class Expanded(Scope,Query):
    match_mode:Literal['phrase','all_terms','any_term']='all_terms'
class SemanticSearchInput(Book,Query):
    limit:int=Field(15,ge=1,le=50)
    cursor:Token|None=None
    snippet_chars:int=Field(360,ge=80,le=1200)
class Fetch(Model):
    id:str=Field(pattern=r'^[1-9][0-9]{0,9}-[1-9][0-9]{0,9}$')
class HealthResult(Model):
    status:Literal['ready','WARMING_UP','degraded']
    server_version:str
    mode:Literal['read_only']
    catalog_ready:bool
    page_index_ready:bool
    title_index_ready:bool
    search_ready:bool
    available_books:int|None=None
    test_code:str|None=None
class LibraryStatsResult(Model):
    catalog_books:int
    ready_books:int
    catalog_only:int
    unavailable:int
    ready_pages:int
class CategoryItem(Model):
    category_id:int|None
    category_name:str
    book_count:int
    ready_books:int
class Categories(Model):categories:list[CategoryItem]
class AuthorSummary(Model):
    author_id:int|None
    author_name:str
    author_death:str
    death_number:int|None
    book_count:int
    ready_books:int
class BookSummary(Model):
    book_id:int
    book_name:str
    author_id:int|None
    author_name:str
    author_death:str
    category_id:int|None
    category_name:str
    edition:str
    major_ondisk:int
    minor_ondisk:int
    source:Literal['personal','abl','catalog']
    readiness_status:Literal['CATALOG_ONLY','CONVERTING','INDEXING','READY','READABLE_UNINDEXED','INCONSISTENT','MISSING_MAP','MISSING_INDEX','FAILED','EXCLUDED']
    is_custom_added:bool
class BookDetails(BookSummary):
    parts:list[str]
    toc_headings_count:int
    total_pages_on_disk:int
    has_local_pdf:bool
    bibliography_card:str
class PageCitation(Page):
    book_name:str
    author_name:str
    author_death:str
    category_name:str
    edition:str
    part:str
    printed_page:int|None
    pdf_page:int|None
    pdf_page_status:Literal['unknown','mapped','conflict']
    has_local_pdf:bool
    chapter_heading:str
    formatted_arabic_citation:str
    citation_status:Literal['metadata_conflict','local_verified']
class Text(Model):
    body:str
    footnotes:str
class PageContent(Text):citation:PageCitation
class Correction(Model):
    field_target:str
    before_text:str|None
    after_text:str|None
    status:str
class SourceVerification(Model):
    citation:PageCitation
    is_custom_added:bool
    indexed_text_sha256:str
    verification:Literal['recorded_hash','recomputed_match','recomputed_mismatch','source_unavailable','verification_not_performed']
    recorded_hash:str|None=None
    raw_matches_index:bool|None=None
    raw:Text|None=None
    corrections:list[Correction]|None=None
class Heading(Model):
    title_id:int
    page_id:int
    parent_id:int
    heading:str
class ResultBatch(Model):
    returned_count:int
    is_complete:bool
    next_cursor:str|None
class BookList(ResultBatch):books:list[BookSummary]
class AuthorList(ResultBatch):authors:list[AuthorSummary]
class TocResult(ResultBatch,Book):
    total_headings:int
    toc:list[Heading]
class ContextWindow(Page):
    pages:list[PageContent]
class BookChunk(ResultBatch,Book):
    pages:list[PageContent]
class SearchHit(Page):
    matched_fields:list[str]
    match_type:str
    match_verified:bool
    excerpt:str
    citation:PageCitation
class SearchCoverage(Model):
    status:Literal['complete','partial_has_more','partial_timeout','partial_candidate_limit','partial_index_unavailable','partial_policy_exclusion','index_changed','cancelled']
    scope_books:int
    searched_books:int
    excluded_books:int
    returned_hits:int
    total_hits:int
    total_hits_relation:Literal['exact','lower_bound']
    is_complete:bool
    next_cursor:str|None
    truncated:bool
class SearchResult(Query):
    coverage:SearchCoverage
    results:list[SearchHit]
class SemanticSearchHit(Page):
    rank:int
    relevance_pct:int
    evidence_count:int
    matched_concepts:str
    excerpt:str
    citation:PageCitation
class SemanticSearchResult(Book,Query):
    concepts_summary:str
    coverage:SearchCoverage
    results:list[SemanticSearchHit]
class ResultID(Model):
    id:str
    title:str
class Results(Model):results:list[ResultID]
class Document(ResultID):
    text:str
    metadata:PageCitation
T=TypeVar('T')
class Envelope(Model,Generic[T]):
    security_boundary:Literal['untrusted_historical_source_data']='untrusted_historical_source_data'
    data:T

TOOLS={
'health_check':(Model,HealthResult,'افحص الجاهزية وعدد الكتب المتاحة. لا يثبت الفحص المحلي اتصال ChatGPT.'),
'library_stats':(Model,LibraryStatsResult,'إحصاءات الكتب والصفحات ضمن النطاق المسموح.'),
'list_categories':(Model,Envelope[Categories],'اعرض التصنيفات وعدد الكتب الجاهزة بكل تصنيف.'),
'list_authors':(Authors,Envelope[AuthorList],'ابحث عن المؤلفين بالاسم أو بسنة الوفاة وتابع بالمؤشر.'),
'list_books':(Books,Envelope[BookList],'اعرض الكتب والطبعات وحالة التحميل مع تصفية المؤلف والقسم.'),
'get_book_info':(Book,Envelope[BookDetails],'تحقق من بيانات الطبعة والمصدر والجاهزية قبل البحث.'),
'get_book_toc':(Toc,Envelope[TocResult],'اعرض عناوين الكتاب المرتبطة بصفحات موجودة.'),
'search_exact':(Exact,Envelope[SearchResult],'ابحث عن عبارة مطبّعة أو اختر strict_characters لمطابقة التشكيل والهمزات. راجع coverage وnext_cursor.'),
'search_expanded':(Expanded,Envelope[SearchResult],'ابحث عن المشتقات والجذور في المتن والحواشي. راجع التغطية قبل ادعاء الاستقصاء.'),
'search':(Query,Results,'نتائج بحث محلية مختصرة. استعمل search_exact للتغطية الكاملة.'),
'fetch':(Fetch,Document,'اقرأ نتيجة بحث بمعرّف الكتاب والصفحة المحلي.'),
'get_page':(Page,Envelope[PageContent],'اقرأ المتن والحاشية والتوثيق لمعرّف صفحة داخلي.'),
'get_context_window':(Window,Envelope[ContextWindow],'اقرأ الصفحة وما يسبقها ويليها بحد خمس صفحات لكل جهة.'),
'get_book_chunk':(Chunk,Envelope[BookChunk],'اقرأ دفعة صفحات إذا سمحت السياسة وتابع بالمؤشر.'),
'get_citation':(Page,Envelope[PageCitation],'وثق صفحة موجودة من الطبعة المحلية وافصل المطبوعة عن PDF.'),
'verify_source':(Verify,Envelope[SourceVerification],'قارن النص بالطبقة الخام واطلب recompute للتحقق الفعلي من بصمة المصدر المتاح.'),
'search_semantic':(SemanticSearchInput,Envelope[SemanticSearchResult],'ابحث بالمعنى والمرادفات والجذور داخل كتاب محدد واحد (يدعم العبارة بين علامتي اقتباس والإلزام + والاستثناء - والبدائل أو). راجع coverage وnext_cursor.')}

