from pydantic import BaseModel,ConfigDict,Field,model_validator
from .pagination import digest
class Policy(BaseModel):
    model_config=ConfigDict(strict=True,extra='forbid',frozen=True)
    public:bool=True
    personal:bool=False
    raw:bool=False
    history:bool=False
    chunks:bool=False
    include:list[int]=Field(default_factory=list,max_length=4096)
    exclude:list[int]=Field(default_factory=list,max_length=4096)
    def allows(self,bid,personal):
        return bid not in self.exclude and (not self.include or bid in self.include) and (self.personal if personal else self.public)
    @property
    def revision(self):return digest(self.model_dump())

