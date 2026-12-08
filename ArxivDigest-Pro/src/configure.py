"""Interactive / CLI tool to update config.yaml domains & interests via natural-language prompts."""
import argparse
import os
import sys

import yaml
from dotenv import load_dotenv

CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
if CURRENT_DIR not in sys.path:
    sys.path.insert(0, CURRENT_DIR)

from llm_client import LLMClient
from prompt_configurator import parse_user_prompt_to_config, save_config_with_backup


def main() -> None:
    load_dotenv()
    parser = argparse.ArgumentParser(
        description="使用自然语言提示词自动修改 ArxivDigest-Pro 的关注领域与兴趣配置"
    )
    parser.add_argument("--config", default="config.yaml", help="配置文件路径")
    parser.add_argument(
        "--prompt",
        default="",
        help="自然语言修改需求，例如：'帮我改成关注世界模型、具身智能和AI安全，排除医疗图像'",
    )
    parser.add_argument(
        "--preview",
        action="store_true",
        help="仅预览解析结果，不写入 config.yaml",
    )
    args = parser.parse_args()

    with open(args.config, "r", encoding="utf-8") as f:
        current_config = yaml.safe_load(f)

    user_prompt = args.prompt.strip()
    if not user_prompt:
        print("当前关注领域：", current_config.get("categories"))
        print("当前研究兴趣：\n" + str(current_config.get("interest", "")).strip())
        print("\n请输入你想修改的新领域/兴趣需求（回车确认）：")
        user_prompt = input("> ").strip()
        if not user_prompt:
            print("未输入任何修改内容，已退出。")
            return

    llm_client = LLMClient()
    updated_config, summary = parse_user_prompt_to_config(
        user_prompt=user_prompt,
        current_config=current_config,
        llm_client=llm_client,
    )

    print("\n================ 配置更新预览 ================")
    print("变更总结：", summary)
    print("新领域 categories：", updated_config["categories"])
    print("新研究兴趣 interest：\n" + updated_config["interest"])
    print("额外评审要求 extra_requirements：\n" + updated_config.get("extra_requirements", ""))
    print(
        f"推送篇数 top_k：{updated_config['pipeline']['top_k']} | "
        f"及格线 pass_threshold：{updated_config['pipeline']['pass_threshold']}"
    )
    print("==============================================\n")

    if args.preview:
        print("预览模式（--preview），未写入文件。")
        return

    backup_path = save_config_with_backup(updated_config, args.config)
    print(f"已更新 {args.config}！（原配置已备份至 {backup_path}）")


if __name__ == "__main__":
    main()
