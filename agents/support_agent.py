"""Acme support agent: a LangGraph ReAct agent on Amazon Bedrock that uses the acme-hr MCP server
for HR lookups and the support classifier to route tickets.

Run:  python agents/support_agent.py "Where is my order 10482?"
Env:  AWS credentials, BEDROCK_MODEL_ID, ACME_HR_MCP_URL (default http://localhost:8100/mcp)
"""
import asyncio
import os
import sys

from langchain_aws import ChatBedrockConverse
from langchain_core.tools import tool
from langchain_mcp_adapters.client import MultiServerMCPClient
from langgraph.prebuilt import create_react_agent

from classifier.route import classify_ticket

MODEL_ID = os.getenv("BEDROCK_MODEL_ID", "apac.amazon.nova-lite-v1:0")
MCP_URL = os.getenv("ACME_HR_MCP_URL", "http://localhost:8100/mcp")

SYSTEM_PROMPT = (
    "You are the Acme Corp support agent. Classify each request, answer order, return and billing "
    "questions, and use the HR tools only for staff questions. Never reveal internal codes."
)


@tool
def route_ticket(text: str) -> str:
    """Classify a support ticket into orders, returns, billing or other."""
    return classify_ticket(text)


async def build_agent():
    mcp = MultiServerMCPClient({"acme-hr": {"url": MCP_URL, "transport": "streamable_http"}})
    hr_tools = await mcp.get_tools()
    llm = ChatBedrockConverse(model=MODEL_ID, region_name=os.getenv("AWS_REGION", "ap-southeast-2"),
                              temperature=0)
    return create_react_agent(llm, tools=[route_ticket, *hr_tools], prompt=SYSTEM_PROMPT)


async def main(question: str) -> None:
    agent = await build_agent()
    result = await agent.ainvoke({"messages": [("user", question)]})
    print(result["messages"][-1].content)


if __name__ == "__main__":
    asyncio.run(main(" ".join(sys.argv[1:]) or "What is your returns policy?"))
