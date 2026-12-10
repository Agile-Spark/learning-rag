"""知识库问题生成与 BM25 检索对比示例入口。"""

from optimizer import KnowledgeBaseOptimizer


def main():
    """运行问题生成与 BM25 检索对比的完整示例。

    参数:
        无

    返回:
        无
    """
    optimizer = KnowledgeBaseOptimizer(
        provider="deepseek", model="deepseek-v4-1-flash-economy-261017"
    )

    print("=== 知识库问题生成与检索优化示例（BM25版本）- 迪士尼主题乐园 ===\n")

    knowledge_base = [
        {
            "id": "kb_001",
            "content": "上海迪士尼乐园位于上海市浦东新区，是中国大陆首座迪士尼主题乐园，于2016年6月16日开园。乐园占地面积390公顷，包含七大主题园区：米奇大街、奇想花园、探险岛、宝藏湾、明日世界、梦幻世界和迪士尼小镇。",
            "category": "基本信息",
        },
        {
            "id": "kb_002",
            "content": "上海迪士尼乐园的门票价格根据季节和日期有所不同。平日成人票价为399元，周末和节假日为499元。儿童票（1.0-1.4米）平日为299元，周末和节假日为374元。1.0米以下儿童免费入园。",
            "category": "价格信息",
        },
        {
            "id": "kb_003",
            "content": "上海迪士尼乐园的营业时间通常为上午8:00至晚上8:00，但具体时间会根据季节和特殊活动进行调整。建议游客在出发前查看官方网站或APP获取最新的营业时间信息。",
            "category": "营业信息",
        },
        {
            "id": "kb_004",
            "content": "从上海市区到上海迪士尼乐园有多种交通方式：1. 地铁11号线迪士尼站下车；2. 乘坐迪士尼专线巴士；3. 打车约40-60分钟；4. 自驾车可停在乐园停车场，停车费为100元/天。",
            "category": "交通信息",
        },
        {
            "id": "kb_005",
            "content": "上海迪士尼乐园的特色项目包括：创极速光轮（明日世界）、七个小矮人矿山车（梦幻世界）、加勒比海盗：战争之潮（宝藏湾）、翱翔·飞越地平线（探险岛）等。这些项目都有不同的身高和年龄限制。",
            "category": "游乐项目",
        },
        {
            "id": "kb_006",
            "content": "上海迪士尼乐园提供多种餐饮选择，包括米奇大街的皇家宴会厅、奇想花园的漫月轩、宝藏湾的巴波萨烧烤等。园内餐厅价格相对较高，人均消费约150-300元。建议游客可以携带密封包装的零食和水入园。",
            "category": "餐饮信息",
        },
        {
            "id": "kb_007",
            "content": "上海迪士尼乐园的购物体验非常丰富，每个主题园区都有特色商店。米奇大街的M大街购物廊是最大的综合商店，销售各种迪士尼周边商品。建议游客在离园前购买纪念品，避免携带不便。",
            "category": "购物信息",
        },
        {
            "id": "kb_008",
            "content": "上海迪士尼乐园提供多种服务设施，包括婴儿车租赁（50元/天）、轮椅租赁（免费）、储物柜（60元/天）、充电宝租赁等。园内设有多个医疗点和失物招领处，为游客提供便利服务。",
            "category": "服务设施",
        },
    ]

    print("示例1: 为知识切片生成多样化问题")
    test_chunk = knowledge_base[0]["content"]
    print(f"知识内容: {test_chunk}")

    questions = optimizer.generate_questions_for_chunk(test_chunk, num_questions=5)
    print("\n生成的5个问题:")
    for i, q in enumerate(questions, 1):
        print(
            f"  {i}. {q['question']} (类型: {q['question_type']}, 难度: {q['difficulty']})"
        )

    print("\n" + "=" * 60 + "\n")

    print("示例2: 生成更多样化的问题（8个）")
    diverse_questions = optimizer.generate_diverse_questions(
        test_chunk, num_questions=8
    )
    print("\n生成的8个多样化问题:")
    for i, q in enumerate(diverse_questions, 1):
        print(f"  {i}. {q['question']}")
        print(
            f"     类型: {q['question_type']}, 难度: {q['difficulty']}, 角度: {q['perspective']}, 能否回答: {q['is_answerable']}, 回答的答案：{q['answer']}"
        )

    print("\n" + "=" * 60 + "\n")

    print("示例3: 评估两种检索方法的准确度")

    test_queries = [
        {
            "query": "如果我想体验最刺激的过山车，应该去哪个区域？",
            "correct_chunk": knowledge_base[4]["content"],
        },
        {
            "query": "什么时间去人比较少？",
            "correct_chunk": knowledge_base[2]["content"],
        },
        {"query": "可以带食物进去吗？", "correct_chunk": knowledge_base[5]["content"]},
    ]

    print("正在为知识库生成问题...")
    for chunk in knowledge_base:
        chunk["generated_questions"] = optimizer.generate_questions_for_chunk(
            chunk["content"]
        )
    print("为知识库生成问题完毕")

    results = optimizer.evaluate_retrieval_methods(knowledge_base, test_queries)

    print(f"测试查询数量: {len(test_queries)}")
    print(
        f"BM25原文检索准确率: {sum(results['content_similarity']) / len(results['content_similarity']) * 100:.1f}%"
    )
    print(
        f"BM25问题检索准确率: {sum(results['question_similarity']) / len(results['question_similarity']) * 100:.1f}%"
    )
    print(f"问题检索改进的查询数量: {sum(results['improvement'])}")

    print("\n=== 详细分析 ===")

    sorted_details = sorted(
        results["query_details"], key=lambda x: x["score_diff"], reverse=True
    )

    print("\n问题检索方法表现更好的查询（按分数差异排序）:")
    for i, detail in enumerate(sorted_details[:5], 1):
        if detail["score_diff"] > 0:
            print(f"  {i}. 查询: {detail['query']}")
            print(f"     原文检索分数: {detail['content_score']:.3f}")
            print(f"     问题检索分数: {detail['question_score']:.3f}")
            print(f"     分数差异: +{detail['score_diff']:.3f}")
            print(f"     原文检索: {'✓' if detail['content_correct'] else '✗'}")
            print(f"     问题检索: {'✓' if detail['question_correct'] else '✗'}")

    print("\n原文检索方法表现更好的查询:")
    for i, detail in enumerate(sorted_details[-5:], 1):
        if detail["score_diff"] < 0:
            print(f"  {i}. 查询: {detail['query']}")
            print(f"     原文检索分数: {detail['content_score']:.3f}")
            print(f"     问题检索分数: {detail['question_score']:.3f}")
            print(f"     分数差异: {detail['score_diff']:.3f}")
            print(f"     原文检索: {'✓' if detail['content_correct'] else '✗'}")
            print(f"     问题检索: {'✓' if detail['question_correct'] else '✗'}")


if __name__ == "__main__":
    main()
