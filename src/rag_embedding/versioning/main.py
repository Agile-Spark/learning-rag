"""知识库版本管理与性能比较示例入口。"""

from manager import KnowledgeBaseVersionManager


def main():
    """演示版本创建、差异对比、性能评估与回归测试流程。

    参数:
        无

    返回:
        无
    """
    # 中转网关通常无 embedding 通道，默认用本地 sentence-transformers
    version_manager = KnowledgeBaseVersionManager(provider="local")

    print("=== 知识库版本管理与性能比较示例（迪士尼主题乐园） ===\n")

    knowledge_base_v1 = [
        {
            "id": "kb_001",
            "content": "上海迪士尼乐园位于上海市浦东新区，是中国大陆首座迪士尼主题乐园，于2016年6月16日开园。",
        },
        {
            "id": "kb_002",
            "content": "上海迪士尼乐园的门票价格：平日成人票价为399元，周末和节假日为499元。",
        },
        {"id": "kb_003", "content": "上海迪士尼乐园营业时间为上午8:00至晚上8:00。"},
    ]

    knowledge_base_v2 = [
        {
            "id": "kb_001",
            "content": "上海迪士尼乐园位于上海市浦东新区，是中国大陆首座迪士尼主题乐园，于2016年6月16日开园。乐园占地面积390公顷，包含七大主题园区。",
        },
        {
            "id": "kb_002",
            "content": "上海迪士尼乐园的门票价格：平日成人票价为399元，周末和节假日为499元。儿童票（1.0-1.4米）平日为299元，周末为374元。1.0米以下儿童免费。",
        },
        {
            "id": "kb_003",
            "content": "上海迪士尼乐园营业时间为上午8:00至晚上8:00，全年无休。建议出发前查看官方网站确认具体时间。",
        },
        {
            "id": "kb_004",
            "content": "从上海市区到迪士尼乐园可以乘坐地铁11号线到迪士尼站，或乘坐迪士尼专线巴士。",
        },
        {
            "id": "kb_005",
            "content": "上海迪士尼乐园的特色项目包括：创极速光轮、七个小矮人矿山车、加勒比海盗等。",
        },
    ]

    print("功能1: 创建知识库版本")
    v1_info = version_manager.create_version(knowledge_base_v1, "v1.0", "基础版本")
    v2_info = version_manager.create_version(knowledge_base_v2, "v2.0", "增强版本")

    print("版本1信息:")
    print(f"  版本名: {v1_info['version_name']}")
    print(f"  描述: {v1_info['description']}")
    print(f"  知识切片数量: {v1_info['statistics']['total_chunks']}")
    print(f"  平均切片长度: {v1_info['statistics']['average_chunk_length']:.0f}字符")

    print("\n版本2信息:")
    print(f"  版本名: {v2_info['version_name']}")
    print(f"  描述: {v2_info['description']}")
    print(f"  知识切片数量: {v2_info['statistics']['total_chunks']}")
    print(f"  平均切片长度: {v2_info['statistics']['average_chunk_length']:.0f}字符")

    print("\n" + "=" * 60 + "\n")

    print("功能2: 版本差异比较")
    comparison = version_manager.compare_versions("v1.0", "v2.0")

    print("版本比较结果:")
    changes = comparison["changes"]
    print(f"  新增知识切片: {len(changes['added_chunks'])}个")
    print(f"  删除知识切片: {len(changes['removed_chunks'])}个")
    print(f"  修改知识切片: {len(changes['modified_chunks'])}个")

    print("\n新增的知识切片:")
    for i, chunk in enumerate(changes["added_chunks"], 1):
        print(f"  {i}. ID: {chunk['id']}")
        print(f"     内容: {chunk['content']}")

    print("\n修改的知识切片:")
    for i, chunk in enumerate(changes["modified_chunks"], 1):
        print(f"  {i}. ID: {chunk['id']}")
        print(f"     旧内容: {chunk['old_content']}")
        print(f"     新内容: {chunk['new_content']}")

    print("\n" + "=" * 60 + "\n")

    print("功能3: 版本性能评估")

    test_queries = [
        {
            "query": "上海迪士尼乐园在哪里？",
            "expected_answer": "浦东新区",
        },  # 关键词包含即正确
        {"query": "门票多少钱？", "expected_answer": "价格"},
        {"query": "营业时间是什么？", "expected_answer": "8:00"},
        {"query": "怎么去迪士尼？", "expected_answer": "地铁"},
        {"query": "有什么好玩的项目？", "expected_answer": "项目"},
    ]

    perf_v1 = version_manager.evaluate_version_performance("v1.0", test_queries)
    perf_v2 = version_manager.evaluate_version_performance("v2.0", test_queries)

    print("版本1性能:")
    print(f"  准确率: {perf_v1['overall_metrics']['accuracy'] * 100:.1f}%")
    print(
        f"  平均响应时间: {perf_v1['overall_metrics']['avg_response_time'] * 1000:.1f}ms"
    )

    print("\n版本2性能:")
    print(f"  准确率: {perf_v2['overall_metrics']['accuracy'] * 100:.1f}%")
    print(
        f"  平均响应时间: {perf_v2['overall_metrics']['avg_response_time'] * 1000:.1f}ms"
    )

    print("\n" + "=" * 60 + "\n")

    print("功能4: 性能比较与建议")
    perf_comparison = version_manager.compare_version_performance(
        "v1.0", "v2.0", test_queries
    )

    print("性能比较结果:")
    comp = perf_comparison["performance_comparison"]
    print(f"  准确率提升: {comp['accuracy']['improvement'] * 100:.1f}%")
    print(f"  响应时间变化: {comp['response_time']['improvement'] * 1000:.1f}ms")
    print(f"  建议: {perf_comparison['recommendation']}")

    print("\n" + "=" * 60 + "\n")

    print("功能5: 回归测试")
    regression_v2 = version_manager.generate_regression_test("v2.0", test_queries)

    print("回归测试结果:")
    print(f"  测试通过率: {regression_v2['pass_rate'] * 100:.1f}%")
    print(f"  测试用例数量: {len(regression_v2['test_results'])}")

    print("\n详细测试结果:")
    for i, result in enumerate(regression_v2["test_results"], 1):
        status = "✓" if result["passed"] else "✗"
        print(f"  {i}. {result['query']} {status}")


if __name__ == "__main__":
    main()
