"""检索：向量、BM25、混合（RRF 融合）。

这里刻意不做任何导入：config 会用到 retrieval.tokenizer，而 retrieval.search 依赖
store（store 又依赖 config），在包初始化里导出会形成循环引用。请直接从子模块导入。
"""
