"""Build sentence/term alignment from the existing PDF text overlays (offline)."""
import json,re,math
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
TERMS='''training-free|学習不要,学習なし,学習を必要としない
fine-tuning|ファインチューニング
finetuning|ファインチューニング
retraining|再学習
healing process|性能回復処理,性能回復の処理,性能回復,性能回復プロセス
healing|性能回復
large language models|大規模言語モデル
large language model|大規模言語モデル
depth pruning|深さ方向の枝刈り,深さ方向の,深さの枝刈り
structured pruning|構造化枝刈り,構造的な枝刈り
unstructured pruning|非構造化枝刈り
linear transformation|線形変換
linear transformations|線形変換
linear transform|線形変換
linear transforms|線形変換
linear mapping|線形写像
linear operation|線形演算
transformer blocks|Transformerブロック
transformer block|Transformerブロック
transformer models|Transformerモデル
transformer model|Transformerモデル
calibration dataset|較正データセット
calibration datasets|較正データセット
calibration data|較正データ
compression ratios|圧縮率
compression ratio|圧縮率
computational overhead|計算オーバーヘッド
computational costs|計算コスト
computational cost|計算コスト
computational resources|計算資源
memory efficiency|メモリ効率
memory requirements|メモリ要件,メモリの必要量
memory|メモリ
hidden states|隠れ状態
hidden state|隠れ状態
hidden dimension|隠れ次元,隠れ層の次元,隠れ状態の次元
cosine distance|コサイン距離
cosine|コサイン
least-squares|最小二乗
least squares|最小二乗
closed-form solution|閉形式解
closed-form|閉形式
analytical solution|解析解
analytical|解析的
numerical optimization|数値最適化
numerical solvers|数値ソルバー
numerical solver|数値ソルバー
numerical|数値的,数値
objective function|目的関数
objective|目的関数
loss function|損失関数
loss|損失
regularization|正則化
regularizer|正則化項
sparsity|スパース性,疎性
orthonormal|正規直交
orthogonal|直交
singular value decomposition|特異値分解
Hadamard product|アダマール積
diagonal matrix|対角行列
identity matrix|単位行列
weight matrix|重み行列
matrix|行列
matrices|行列
multi-head attention|マルチヘッド注意,マルチヘッドアテンション
layer normalization|層正規化,レイヤー正規化
attention|注意,アテンション
residual|残差
activation outputs|活性出力
activations|活性
activation|活性
parameters|パラメータ
parameter|パラメータ
architectural|アーキテクチャ
architectures|アーキテクチャ
architecture|アーキテクチャ
benchmarks|ベンチマーク
benchmark|ベンチマーク
performance|性能
accuracy|正解率,精度
perplexity|パープレキシティ,困惑度
compression|圧縮
pruning|枝刈り
pruned|枝刈りした,枝刈りする
layers|層
layer|層
blocks|ブロック
block|ブロック
models|モデル
model|モデル
methods|手法
method|手法
approaches|手法,アプローチ
approach|手法,アプローチ
framework|枠組み,フレームワーク
hypothesis|仮説
training|学習
inference|推論
quantization|量子化
distillation|蒸留
calibration|較正
datasets|データセット
dataset|データセット
data|データ
samples|サンプル
sample|サンプル
tokens|トークン
token|トークン
optimization|最適化
optimizer|オプティマイザ
learning rate|学習率
batch size|バッチサイズ
epochs|エポック
ablation studies|アブレーション実験,アブレーション
ablation study|アブレーション実験,アブレーション
ablation|アブレーション
experiments|実験
experiment|実験
baseline|ベースライン
baselines|ベースライン
results|結果
result|結果
robustness|頑健性
robust|頑健
generalizability|汎化性
generalization|汎化
stability|安定性
stable|安定
convergence|収束
converge|収束
overfitting|過学習
masking|マスキング
random|ランダム
data augmentation|データ拡張
self-generated|自己生成
instruction datasets|指示データセット
instruction-tuned|指示チューニング済み
plain text|プレーンテキスト,平文
open-source library|オープンソースライブラリ
open-source|オープンソース
library|ライブラリ
hardware|ハードウェア
environmental impact|環境影響
emissions|排出量
energy|エネルギー
speed|速度
weights|重み
weight|重み
output|出力
input|入力
vectors|ベクトル
vector|ベクトル
norm|ノルム
distance|距離
estimation|推定
estimated|推定した,推定された,推定
estimate|推定
optimal|最適
cut index|切断インデックス,切断位置
contiguous|連続する,連続した
non-consecutive|非連続
consecutive|連続
Appendix|付録
supplementary material|補足資料
Section|節
Figure|図
Table|表'''
lex=[(x.split('|')[0],x.split('|')[1].split(',')) for x in TERMS.splitlines()]
lex.sort(key=lambda x:-len(x[0]))
def overlap(a,b):return max(0,min(a[2],b[2])-max(a[0],b[0]))*max(0,min(a[3],b[3])-max(a[1],b[1]))
def stream(page,side,box):
 spans=[]
 for index,l in enumerate(page[side]):
  l=dict(l, _index=index)
  b=l['box']; area=max(.01,(b[2]-b[0])*(b[3]-b[1]))
  if overlap(b,box)/area>.55:spans.append(l)
 # PDF extraction order differs in the translation; recover visual reading order.
 rows=[]
 for l in sorted(spans,key=lambda l:(l['box'][1],l['box'][0])):
  cy=(l['box'][1]+l['box'][3])/2
  row=next((r for r in rows[-3:] if abs(r[0]-cy)<max(2,l['size']*.32)),None)
  if row:row[1].append(l)
  else:rows.append([cy,[l]])
 text=''; coords=[]
 for _,row in rows:
  for l in sorted(row,key=lambda l:l['box'][0]):
   t=l['text'];b=l['box'];n=len(t)
   if text and not text[-1].isspace():
    if text.endswith('-') and side=='en':text=text[:-1];coords.pop()
    elif side=='en':text+=' ';coords.append(None)
   for j,c in enumerate(t):
    if abs(l['dir'][1])>.5:cb=[b[0],b[3]-(j+1)/n*(b[3]-b[1]),b[2],b[3]-j/n*(b[3]-b[1])]
    else:cb=[b[0]+j/n*(b[2]-b[0]),b[1],b[0]+(j+1)/n*(b[2]-b[0]),b[3]]
    text+=c;coords.append(cb+[l["_index"],j,j+1])
 return text,coords

def sentences(t,side):
 ends=[]
 if side=='ja':ends=[m.end() for m in re.finditer('[。！？]',t)]
 else:
  for m in re.finditer(r'[.!?](?:[”"’)]*)(?=\s+|$)',t):
   prefix=t[:m.start()]
   if re.search(r'\b(?:Fig|Eq|Sec|Dr|Mr|Ms|Prof|al|vs|e\.g|i\.e|et|A)\.?$',prefix,re.I):continue
   if m.start()>0 and t[m.start()-1].isdigit() and re.match(r'\s*[0-9]',t[m.end():]):continue
   ends.append(m.end())
 ends.append(len(t));out=[];start=0
 for end in sorted(set(ends)):
  if t[start:end].strip():out.append((start,end))
  start=end
 return out or [(0,len(t))]

def boxes(coords,start,end):
 out=[]
 for b in coords[start:end]:
  if not b:continue
  if out and out[-1][4]==b[4] and abs(out[-1][1]-b[1])<.8 and abs(out[-1][3]-b[3])<.8 and b[0]-out[-1][2]<5 and b[0]>=out[-1][0]:out[-1][2]=max(out[-1][2],b[2]);out[-1][6]=b[6]
  else:out.append(b.copy())
 return [[round(v,3) for v in b[:4]]+b[4:] for b in out]

def align(es,js):
 # Monotonic sentence alignment; split/merged sentences stay together.
 n,m=len(es),len(js);dp={(0,0):(0,[])}
 et=sum(b-a for a,b in es) or 1;jt=sum(b-a for a,b in js) or 1
 for i in range(n+1):
  for j in range(m+1):
   if (i,j) not in dp:continue
   cost,path=dp[i,j]
   for a,b in [(1,1),(1,2),(2,1),(1,3),(3,1)]:
    if i+a>n or j+b>m:continue
    el=(es[i+a-1][1]-es[i][0])/et;jl=(js[j+b-1][1]-js[j][0])/jt
    v=cost+abs(math.log((el+.01)/(jl+.01)))+.65*(a+b-2)
    key=i+a,j+b
    if key not in dp or v<dp[key][0]:dp[key]=(v,path+[(i,i+a,j,j+b)])
 return dp.get((n,m),(0,[(0,n,0,m)]))[1]

def build_alignment(data):
 fine=[]
 for r in data['regions']:
  p=data['pages'][r['page']-1]; et,ec=stream(p,'en',r['en']);jt,jc=stream(p,'ja',r['ja'])
  if not et.strip() or not jt.strip():continue
  es=sentences(et,'en');js=sentences(jt,'ja')
  for k,(a,b,c,d) in enumerate(align(es,js)):
   ea,eb=es[a][0],es[b-1][1];ja,jb=js[c][0],js[d-1][1]
   e,j=et[ea:eb],jt[ja:jb]; entry={'id':r['id']+':s'+str(k),'parent':r['id'],'page':r['page'],'en':boxes(ec,ea,eb),'ja':boxes(jc,ja,jb),'text':{'en':e.strip(),'ja':j.strip()},'words':[]}
   occupied={'en':set(),'ja':set()}
   def add_matches(en,variants,exact=False):
    epat=re.escape(en)
    if en[0].isascii() and en[0].isalnum():epat=r'(?<![A-Za-z])'+epat
    if en[-1].isascii() and en[-1].isalnum():epat+=r'(?![A-Za-z])'
    em=list(re.finditer(epat,e,0 if exact else re.I));jm=[]
    for v in variants:jm.extend(re.finditer(re.escape(v),j,re.I))
    em=[x for x in em if not occupied['en'].intersection(range(x.start(),x.end()))]
    jm=sorted([x for x in jm if not occupied['ja'].intersection(range(x.start(),x.end()))],key=lambda x:x.start())
    if not em or not jm:return
    # Multiple mentions may correspond to one mention in the translation.
    for ix,x in enumerate(em):
     y=jm[min(len(jm)-1,round(ix*(len(jm)-1)/max(1,len(em)-1)))]
     entry['words'].append({'id':entry['id']+':w'+str(len(entry['words'])),'page':r['page'],'en':boxes(ec,ea+x.start(),ea+x.end()),'ja':boxes(jc,ja+y.start(),ja+y.end()),'text':{'en':x.group(),'ja':y.group()}})
     occupied['en'].update(range(x.start(),x.end()));occupied['ja'].update(range(y.start(),y.end()))
   for en,variants in lex:add_matches(en,variants)
   # Unchanged names, abbreviations, and numbers are matched inside their sentence.
   for token in sorted(set(re.findall(r'[A-Za-z][A-Za-z0-9_−–.-]{1,}|\d+(?:\.\d+)?%?',e)),key=lambda x:-len(x)):
    if len(token)>1:add_matches(token,[token],True)
   fine.append(entry)
 return fine


if __name__ == "__main__":
 s=(ROOT/'reader-data.js').read_text(); data=json.loads(s.split('=',1)[1].rstrip(';\n'))
 fine=build_alignment(data)
 (ROOT/'alignment-data.js').write_text('window.READER_ALIGNMENT='+json.dumps(fine,ensure_ascii=False,separators=(',',':'))+';')
 print('Sentence groups:',len(fine),'Term pairs:',sum(len(item['words']) for item in fine))
