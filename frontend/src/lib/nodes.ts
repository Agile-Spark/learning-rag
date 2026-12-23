// 智能问答图里各节点的中文名
export const NODE_LABEL: Record<string, string> = {
  initialize: "初始化",
  classify_intent: "意图识别",
  rewrite_query: "问题改写",
  plan_query: "检索规划",
  dense_retrieval: "向量检索",
  sparse_retrieval: "关键词检索",
  fusion: "结果融合",
  rerank: "重排序",
  evaluate_retrieval: "证据评估",
  assemble_context: "上下文组装",
  generate_answer: "生成回答",
  validate_answer: "答案校验",
  quality_gate: "质量把关",
  format_response: "格式化",
  persist_trace: "保存轨迹",
};
