"""MCP servers（stdio）：tw-road-geo、tw-streetview、tw-traffic-opendata、intersection-describer。

各 server 只是函式庫的薄包裝，彼此不透過 MCP 互相呼叫；每個 server 只讀取自己需要的金鑰。
"""
