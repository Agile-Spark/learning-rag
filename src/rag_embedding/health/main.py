"""知识库健康度检查示例入口。"""

from checker import KnowledgeBaseHealthChecker


def main():
    """运行知识库健康度检查并打印示例报告。

    参数:
        无

    返回:
        无
    """
    checker = KnowledgeBaseHealthChecker(
        provider="deepseek", model="deepseek-v4-1-flash-economy-261017"
    )

    print("=== 知识库健康度检查示例 ===\n")

    knowledge_base = [
        {
            "id": "kb_001",
            "content": "上海迪士尼乐园位于上海市浦东新区，是中国大陆首座迪士尼主题乐园，于2016年6月16日开园。乐园占地面积390公顷，包含七大主题园区。",
            "last_updated": "2024-01-15",
        },
        {
            "id": "kb_002",
            "content": "上海迪士尼乐园的门票价格：平日成人票价为399元，周末和节假日为499元。儿童票平日为299元，周末为374元。",
            "last_updated": "2023-12-01",  # 故意设置为较旧的时间
        },
        {
            "id": "kb_003",
            "content": "上海迪士尼乐园门票价格：成人票平日350元，周末450元。儿童票平日250元，周末350元。",  # 故意设置冲突的价格
            "last_updated": "2024-02-01",
        },
        {
            "id": "kb_004",
            "content": "上海迪士尼乐园营业时间为上午8:00至晚上8:00，全年无休。",
            "last_updated": "2024-01-20",
        },
        {
            "id": "kb_005",
            "content": "从上海市区到迪士尼乐园可以乘坐地铁11号线到迪士尼站，或乘坐迪士尼专线巴士。",
            "last_updated": "2024-01-10",
        },
    ]

    test_queries = [
        {"query": "上海迪士尼乐园在哪里？", "expected_answer": "浦东新区"},
        {"query": "门票多少钱？", "expected_answer": "价格信息"},
        {"query": "营业时间是什么？", "expected_answer": "8:00-20:00"},
        {"query": "怎么去迪士尼？", "expected_answer": "地铁11号线"},
        {
            "query": "有什么特别活动？",  # 知识库中没有相关信息
            "expected_answer": "活动信息",
        },
        {
            "query": "停车费是多少？",  # 知识库中没有相关信息
            "expected_answer": "停车费信息",
        },
    ]

    health_report = checker.generate_health_report(knowledge_base, test_queries)

    print("=== 知识库健康度报告 ===\n")

    print(f"整体健康度评分: {health_report['overall_health_score']:.2f}")
    print(f"健康等级: {health_report['health_level']}")
    print(f"检查时间: {health_report['check_date']}")

    print("\n" + "=" * 60 + "\n")

    print("=== 详细分析 ===\n")

    print("1. 缺少的知识分析:")
    missing = health_report["missing_knowledge"]
    print(
        f"   覆盖率: {health_report['missing_knowledge']['coverage_score'] * 100:.1f}%"
    )
    print(f"   缺少知识点数量: {len(missing['missing_knowledge'])}")
    for i, item in enumerate(missing["missing_knowledge"][:3], 1):
        print(f"   {i}. 查询: {item['query']}")
        print(f"      缺少方面: {item['missing_aspect']}")
        print(f"      重要性: {item['importance']}")

    print("\n" + "-" * 40 + "\n")

    print("2. 过期的知识分析:")
    outdated = health_report["outdated_knowledge"]
    print(f"   新鲜度评分: {outdated['freshness_score']:.2f}")
    print(f"   过期知识点数量: {len(outdated['outdated_knowledge'])}")
    for i, item in enumerate(outdated["outdated_knowledge"][:3], 1):
        print(f"   {i}. 切片ID: {item['chunk_id']}")
        print(f"      过期方面: {item['outdated_aspect']}")
        print(f"      严重程度: {item['severity']}")

    print("\n" + "-" * 40 + "\n")

    print("3. 冲突的知识分析:")
    conflicting = health_report["conflicting_knowledge"]
    print(f"   一致性评分: {conflicting['consistency_score']:.2f}")
    print(f"   冲突数量: {len(conflicting['conflicting_knowledge'])}")
    for i, item in enumerate(conflicting["conflicting_knowledge"][:3], 1):
        print(f"   {i}. 冲突类型: {item['conflict_type']}")
        print(f"      相关切片: {item['chunk_ids']}")
        print(f"      严重程度: {item['severity']}")

    print("\n" + "=" * 60 + "\n")

    print("=== 改进建议 ===\n")
    for i, recommendation in enumerate(health_report["recommendations"], 1):
        print(f"{i}. {recommendation}")


if __name__ == "__main__":
    main()
