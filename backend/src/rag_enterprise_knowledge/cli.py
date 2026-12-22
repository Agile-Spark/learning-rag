"""企业知识库 RAG 流水线命令行模块。"""

from pathlib import Path

import click
from core.pipeline import Pipeline, configs, preprocess_configs


@click.group()
def cli():
    """企业知识库 RAG 流水线命令行入口。"""


@cli.command()
def download_models():
    """下载 Docling 解析 PDF 所需的模型文件。"""
    click.echo("Downloading docling models...")
    Pipeline.download_docling_models()


@cli.command()
@click.option(
    "--parallel/--sequential",
    default=True,
    help="Run parsing in parallel or sequential mode",
)
@click.option(
    "--chunk-size", default=2, help="Number of PDFs to process in each worker"
)
@click.option("--max-workers", default=10, help="Number of parallel worker processes")
def parse_pdfs(parallel, chunk_size, max_workers):
    """解析工作目录下的 PDF 年报报告。

    参数:
        parallel: 是否并行解析，默认 True
        chunk_size: 每个工作进程一次处理的 PDF 数量，默认 2
        max_workers: 并行工作进程数，默认 10

    返回:
        无
    """
    root_path = Path.cwd()
    pipeline = Pipeline(root_path)

    click.echo(
        f"Parsing PDFs (parallel={parallel}, chunk_size={chunk_size}, max_workers={max_workers})"
    )
    pipeline.parse_pdf_reports(
        parallel=parallel, chunk_size=chunk_size, max_workers=max_workers
    )


@cli.command()
@click.option(
    "--max-workers", default=10, help="Number of workers for table serialization"
)
def serialize_tables(max_workers):
    """对已解析报告中的表格进行序列化处理。

    参数:
        max_workers: 表格序列化使用的线程工作数，默认 10

    返回:
        无
    """
    root_path = Path.cwd()
    pipeline = Pipeline(root_path)

    click.echo(f"Serializing tables (max_workers={max_workers})...")
    pipeline.serialize_tables(max_workers=max_workers)


@cli.command()
@click.option(
    "--config",
    type=click.Choice(["ser_tab", "no_ser_tab"]),
    default="no_ser_tab",
    help="Configuration preset to use",
)
def process_reports(config):
    """按所选预处理配置对解析结果执行流水线后续阶段。

    参数:
        config: 预处理配置预设名称，可选 ser_tab 或 no_ser_tab，默认 no_ser_tab

    返回:
        无
    """
    root_path = Path.cwd()
    run_config = preprocess_configs[config]
    pipeline = Pipeline(root_path, run_config=run_config)

    click.echo(f"Processing parsed reports (config={config})...")
    pipeline.process_parsed_reports()


@cli.command()
@click.option(
    "--config",
    type=click.Choice(
        [
            "base",
            "pdr",
            "max",
            "max_no_ser_tab",
            "max_nst_o3m",
            "max_st_o3m",
            "ibm_llama70b",
            "ibm_llama8b",
            "gemini_thinking",
        ]
    ),
    default="base",
    help="Configuration preset to use",
)
def process_questions(config):
    """按所选 RAG 配置对问题集执行问答处理。

    参数:
        config: 运行配置预设名称（如 base、pdr、max 等），默认 base

    返回:
        无
    """
    root_path = Path.cwd()
    run_config = configs[config]
    pipeline = Pipeline(root_path, run_config=run_config)

    click.echo(f"Processing questions (config={config})...")
    pipeline.process_questions()


if __name__ == "__main__":
    cli()
