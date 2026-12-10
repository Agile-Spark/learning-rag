"""对话知识提取与沉淀示例入口。"""

from extractor import ConversationKnowledgeExtractor


def main():
    extractor = ConversationKnowledgeExtractor(
        provider="deepseek", model="deepseek-v4-1-flash-economy-261017"
    )

    print("=== 对话知识提取与沉淀示例===\n")

    sample_conversations = [
        """
用户: "我想去上海迪士尼乐园玩，门票多少钱？"
AI: "上海迪士尼乐园的门票价格根据日期有所不同。平日成人票价为399元，周末和节假日为499元。儿童票（1.0-1.4米）平日为299元，周末为374元。1.0米以下儿童免费。"
用户: "需要提前预订吗？"
AI: "建议提前预订，特别是周末和节假日，可以通过官方网站或第三方平台预订。"
用户: "从浦东机场怎么去？"
AI: "从浦东机场到迪士尼乐园可以乘坐地铁2号线到广兰路站，然后换乘11号线到迪士尼站，全程约1小时。也可以打车，约40分钟。"
""",
        """
用户: "迪士尼乐园今天开放吗？"
AI: "上海迪士尼乐园通常每天开放，营业时间为上午8:00至晚上8:00。但建议您出发前查看官方网站或APP确认具体营业时间，因为可能会因特殊活动或维护调整。"
用户: "现在人多不多？"
AI: "人流量会因日期、季节和活动而变化。周末、节假日和寒暑假通常人较多。建议您查看官方APP的实时人流量信息，或关注社交媒体上的游客分享。"
用户: "有什么必玩的项目？"
AI: "上海迪士尼乐园的必玩项目包括：创极速光轮（明日世界）、七个小矮人矿山车（梦幻世界）、加勒比海盗：战争之潮（宝藏湾）、翱翔·飞越地平线（探险岛）等。"
""",
        """
用户: "带小孩去迪士尼需要注意什么？"
AI: "带小孩去迪士尼需要注意：1. 身高限制，部分项目有身高要求；2. 准备防晒、雨具等；3. 带些零食和水；4. 建议下载官方APP查看实时排队时间；5. 可以租用婴儿车；6. 注意安全，看管好孩子。"
用户: "停车费怎么收？"
AI: "上海迪士尼乐园停车场收费为100元/天，建议提前到达，因为停车场可能会满。也可以选择地铁出行，11号线迪士尼站就在乐园门口。"
用户: "可以带食物进去吗？"
AI: "可以携带密封包装的零食和水，但不能带玻璃瓶、酒精饮料等。园内有多个餐厅和小吃店，价格相对较高，建议合理安排。"
""",
    ]

    print("示例1: 从单次对话中提取知识")
    conversation = sample_conversations[0]
    print(f"对话内容:\n{conversation}")

    extracted = extractor.extract_knowledge_from_conversation(conversation)
    print("\n提取的知识点:")
    for i, knowledge in enumerate(extracted["extracted_knowledge"], 1):
        print(f"  {i}. 类型: {knowledge['knowledge_type']}")
        print(f"     内容: {knowledge['content']}")
        print(f"     置信度: {knowledge['confidence']}")
        print(f"     分类: {knowledge['category']}")

    print(f"\n对话摘要: {extracted['conversation_summary']}")
    print(f"用户意图: {extracted['user_intent']}")

    print("\n" + "=" * 60 + "\n")

    print("示例2: 批量提取知识")
    all_knowledge = extractor.batch_extract_knowledge(sample_conversations)
    print(f"总共提取了 {len(all_knowledge)} 个知识点")

    print("\n所有知识点:")
    for key, count in extractor.knowledge_frequency.most_common():
        print(f"  {key}: {count}次")

    print("\n" + "=" * 60 + "\n")

    print("示例3: 合并相似知识")
    merged_knowledge = extractor.merge_similar_knowledge(all_knowledge)
    print(f"合并后剩余 {len(merged_knowledge)} 个知识点")

    print("\n合并后的知识点:")
    for i, knowledge in enumerate(merged_knowledge, 1):
        print(f"  {i}. 类型: {knowledge.get('knowledge_type', '未知')}")
        print(f"     内容: {knowledge['content']}")
        print(f"     频率: {knowledge.get('frequency', 1)}次")
        print(f"     置信度: {knowledge.get('confidence', 0.5)}")
        print(f"     分类: {knowledge.get('category', '未知')}")
        print(f"     关键词: {knowledge.get('keywords', [])}")
        print(f"     来源: {knowledge.get('sources', [])}")
        print()

    print("\n" + "=" * 60 + "\n")


if __name__ == "__main__":
    main()
