"""Thin MCP tool wrappers over existing TwiggyCore services."""

from .carts import register_cart_tools
from .orders import register_order_tools
from .restaurants import register_restaurant_tools


def register_all_tools(mcp) -> None:
    register_restaurant_tools(mcp)
    register_cart_tools(mcp)
    register_order_tools(mcp)


__all__ = ["register_all_tools"]
