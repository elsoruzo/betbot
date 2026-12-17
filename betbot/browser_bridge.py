"""
Bridge to browser evaluation for feeds that need UI context (e.g. Winline data_ng).
"""

import json
from typing import Any, Dict, List, Optional

from .feed_base import FeedError


class BrowserBridge:
    """Helper to run browser.evaluate from Python code."""

    def __init__(self):
        self.tab_id = "tab_400a6f43-9f98-4ffa-a3f3-83b6cd2633a4"  # Known open tab

    def evaluate(self, script: str) -> Any:
        """
        Execute JavaScript in browser context and return result.
        
        Args:
            script: JavaScript code to run (should return JSON-serializable data)
            
        Returns:
            Result from browser.evaluate
            
        Raises:
            FeedError: if browser access fails or script returns error
        """
        try:
            # This would be called from Code Mode context
            # In production, this might be an HTTP call to a Code Mode server
            # or a direct subprocess call
            raise FeedError("Browser bridge requires Code Mode integration")
            
        except Exception as e:
            raise FeedError(f"Browser evaluation failed: {str(e)}")

    def get_winline_prematch_events(self) -> List[Dict[str, Any]]:
        """
        Extract prematch events and 1X2 odds from Winline browser context.
        
        Returns:
            List of dicts with keys: id, home, away, draw, timestamp, members
        """
        script = """
        const result = [];
        const api = window.apiWlb;
        if (!api) {
            return {error: "apiWlb not found"};
        }

        try {
            const events = api.Events?.data || [];
            const lines = api.linesPrematch?.data || [];

            for (const event of events) {
                if (!event.id || !event.members || event.members.length < 2) continue;

                const event_lines = lines.filter(line => line.idEvent === event.id);
                const main_line = event_lines.find(line => line.mainLine?.V);

                let home = null, draw = null, away = null;

                if (main_line && main_line.mainLine?.V) {
                    const v = main_line.mainLine.V;
                    if (Array.isArray(v) && v.length >= 2) {
                        home = v[0];  // P1
                        away = v[v.length - 1];  // P2
                        if (v.length >= 3) {
                            draw = v[1];  // X
                        }
                    }
                }

                result.push({
                    id: event.id,
                    home: home,
                    away: away,
                    draw: draw,
                    timestamp: event.date || null,
                    members: event.members.map(m => m.name).slice(0, 2)
                });
            }
        } catch (e) {
            return {error: "Processing failed: " + e.message};
        }

        return result;
        """

        result = self.evaluate(script)
        
        if isinstance(result, dict) and "error" in result:
            raise FeedError(f"Winline browser script error: {result['error']}")
        
        if not isinstance(result, list):
            raise FeedError("Winline browser script returned unexpected data type")
            
        return result


# Global bridge instance
_bridge = None


def get_browser_bridge() -> BrowserBridge:
    """Get singleton browser bridge instance."""
    global _bridge
    if _bridge is None:
        _bridge = BrowserBridge()
    return _bridge