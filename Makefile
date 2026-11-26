.PHONY: help test build-scx demo experiment clean

help:
	@echo "make test        运行单元测试"
	@echo "make build-scx   构建 scx_agent 与示例调度器"
	@echo "make demo        运行一次自适应闭环演示（latency）"
	@echo "make experiment  跑完整对比实验并汇总结果"

test:
	python3 -m unittest discover -s tests -v

build-scx:
	bash scripts/build_scx.sh

demo:
	sudo bash scripts/run_demo.sh latency

experiment:
	sudo bash scripts/run_experiment.sh

clean:
	rm -rf build results/logs results/summary.* __pycache__ .pytest_cache
	find . -name '__pycache__' -type d -prune -exec rm -rf {} +
