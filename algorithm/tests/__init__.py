"""algorithm 包的单元测试（stdlib unittest，零第三方依赖）。

单独一个 `__init__.py` 的理由：`python -m unittest tests.test_listening` 要靠它把
`tests` 变成真包。否则 `tests` 只是命名空间包，一旦环境里装了任何一个带
`tests/__init__.py` 的第三方包，site-packages 那个"真包"会赢过本目录，
导入到的就不是这份测试了。
"""
