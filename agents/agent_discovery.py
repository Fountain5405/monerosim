#!/usr/bin/env python3
"""Agent discovery via JSON registry files in the shared state directory.

Default location is /tmp/monerosim_shared, overridable via the
MONEROSIM_SHARED_DIR environment variable (see base_agent.DEFAULT_SHARED_DIR).
"""

import json
import logging
from typing import Dict, Any
from pathlib import Path
import time

from .base_agent import DEFAULT_SHARED_DIR


class AgentDiscoveryError(Exception):
    """Exception raised for agent discovery related errors."""
    pass


class AgentDiscovery:
    """Reads the agent registry (agent_registry.json) from the shared state dir."""
    
    def __init__(self, shared_state_dir: str = DEFAULT_SHARED_DIR):
        """
        Initialize the AgentDiscovery with the shared state directory.
        
        Args:
            shared_state_dir: Path to the directory containing agent registry files.
                            Defaults to base_agent.DEFAULT_SHARED_DIR
                            ("/tmp/monerosim_shared" unless overridden by
                            the MONEROSIM_SHARED_DIR env var).
        """
        self.shared_state_dir = Path(shared_state_dir)
        self.logger = self._setup_logger()
        # Unified cache system
        self._caches = {
            'registry': {'data': None, 'time': 0, 'ttl': 5},
        }
        
        # Ensure the shared state directory exists
        try:
            self.shared_state_dir.mkdir(parents=True, exist_ok=True)
            self.logger.info(f"AgentDiscovery initialized with shared state directory: {self.shared_state_dir}")
        except Exception as e:
            self.logger.error(f"Failed to create shared state directory: {e}")
            raise AgentDiscoveryError(f"Failed to create shared state directory: {e}")
    
    def _setup_logger(self) -> logging.Logger:
        logger = logging.getLogger("AgentDiscovery")
        
        # Set default level if not already configured
        if not logger.handlers:
            logger.setLevel(logging.DEBUG)
            
            # Create console handler
            console_handler = logging.StreamHandler()
            console_handler.setLevel(logging.DEBUG)
            
            # Create formatter
            formatter = logging.Formatter(
                '%(asctime)s - %(name)s - %(levelname)s - %(message)s'
            )
            console_handler.setFormatter(formatter)
            
            # Add handler to logger
            logger.addHandler(console_handler)
        
        return logger
    
    def _is_cache_valid(self, cache_name: str) -> bool:
        cache = self._caches.get(cache_name)
        if not cache:
            return False
        return (time.time() - cache['time']) < cache['ttl']
    
    def _load_registry_file(self, file_path: Path) -> Dict[str, Any]:
        """
        Load and parse a registry file with error handling.
        
        Args:
            file_path: Path to the registry file.
            
        Returns:
            Parsed registry data.
            
        Raises:
            AgentDiscoveryError: If the file cannot be loaded or parsed.
        """
        try:
            if not file_path.exists():
                self.logger.warning(f"Registry file not found: {file_path}")
                return {}
            
            with open(file_path, 'r') as f:
                data = json.load(f)
            
            self.logger.debug(f"Successfully loaded registry file: {file_path}")
            return data
            
        except json.JSONDecodeError as e:
            error_msg = f"Invalid JSON in registry file {file_path}: {e}"
            self.logger.error(error_msg)
            raise AgentDiscoveryError(error_msg)
            
        except Exception as e:
            error_msg = f"Failed to load registry file {file_path}: {e}"
            self.logger.error(error_msg)
            raise AgentDiscoveryError(error_msg)
    
    def get_agent_registry(self, force_refresh: bool = False) -> Dict[str, Any]:
        """
        Load and return the agent registry from the shared state directory.

        Reads only agent_registry.json (every caller wants just its agents
        list; the directory also holds one JSON file per user agent, which
        used to be parsed on every call).

        Args:
            force_refresh: If True, bypass the cache and reload from disk.

        Returns:
            {"agents": <agents list from agent_registry.json, {} if absent or
            unreadable>, "last_updated": <time>}.
        """
        # Return cached data if valid and not forcing refresh
        if not force_refresh and self._caches['registry']['data'] is not None and self._is_cache_valid('registry'):
            self.logger.debug("Returning cached agent registry")
            return self._caches['registry']['data']

        self.logger.info("Loading agent registry from shared state directory")

        try:
            data = self._load_registry_file(self.shared_state_dir / "agent_registry.json")
        except AgentDiscoveryError:
            data = {}  # already logged; an unreadable registry reads as empty
        agents = data["agents"] if isinstance(data, dict) and "agents" in data else data
        registry = {"agents": agents, "last_updated": time.time()}

        self._caches['registry']['data'] = registry
        self._caches['registry']['time'] = time.time()

        self.logger.info(f"Successfully loaded agent registry with {len(registry['agents'])} agents")
        return registry


if __name__ == "__main__":
    # Example usage
    try:
        discovery = AgentDiscovery()
        registry = discovery.get_agent_registry()
        print(f"Registry: {json.dumps(registry, indent=2)}")
    except Exception as e:
        print(f"Error: {e}")
