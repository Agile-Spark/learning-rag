"""从 ModelScope 下载 BGE Reranker 并演示查询-文档相关性打分。"""

from modelscope import snapshot_download

model_dir = snapshot_download(
    "BAAI/bge-reranker-large", cache_dir="/root/autodl-tmp/models"
)

from transformers import AutoModelForSequenceClassification, AutoTokenizer

tokenizer = AutoTokenizer.from_pretrained(
    "/root/autodl-tmp/models/BAAI/bge-reranker-large"
)
model = AutoModelForSequenceClassification.from_pretrained(
    "/root/autodl-tmp/models/BAAI/bge-reranker-large"
)
model.eval()

pairs = [["what is panda?", "The giant panda is a bear species endemic to China."]]
inputs = tokenizer(pairs, padding=True, truncation=True, return_tensors="pt")
scores = model(**inputs).logits.view(-1).float()
print(scores)

pairs = [
    ["what is panda?", "The giant panda is a bear species endemic to China."],
    ["what is panda?", "Pandas are cute."],
    ["what is panda?", "The Eiffel Tower is in Paris."],
]
inputs = tokenizer(pairs, padding=True, truncation=True, return_tensors="pt")
scores = model(**inputs).logits.view(-1).float()
print(scores)