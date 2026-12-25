import io, json, hashlib,sys,tracemalloc
from pathlib import Path
sys.path.insert(0,str(Path(__file__).parent/'app'))
from receipt_stream import Document
from tally_errors import ConnectorError
v={'note':'₹'*300,'rows':[1,2,3]}
data=json.dumps(dict(ledgers=['abc']*1000,source_evidence=dict(histories={},monthly={str(i):v for i in range(12000)}),tail='ok'),ensure_ascii=False).encode()
tracemalloc.start()
for i,(key,item) in enumerate(Document(io.BytesIO(data)).monthly(hashlib.sha256(data).hexdigest())):
    assert key==str(i) and item==v
assert i==11999
print(len(data),tracemalloc.get_traced_memory())
tracemalloc.stop()
try:
    for _ in Document(io.BytesIO(data)).monthly('invalid'):
        pass
except ConnectorError:
    print('Digest mismatch correctly rejected')
else:
    raise AssertionError()
