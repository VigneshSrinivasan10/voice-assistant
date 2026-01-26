#!/usr/bin/env python3
"""
Simple monitoring script for the Voice Assistant on MiniPC
"""

import requests
import time
import json
import logging
import os
from datetime import datetime
from pathlib import Path

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    handlers=[
        logging.FileHandler('logs/monitor.log'),
        logging.StreamHandler()
    ]
)
logger = logging.getLogger(__name__)

class VoiceAssistantMonitor:
    def __init__(self, base_url="http://localhost:7860"):
        self.base_url = base_url
        self.health_url = f"{base_url}/health"
        self.status_url = f"{base_url}/status"
        self.start_time = time.time()
    
    def check_health(self):
        """Check if the service is healthy"""
        try:
            response = requests.get(self.health_url, timeout=5)
            if response.status_code == 200:
                return True, response.json()
            else:
                return False, {"error": f"HTTP {response.status_code}"}
        except requests.exceptions.RequestException as e:
            return False, {"error": str(e)}
    
    def check_status(self):
        """Check detailed status"""
        try:
            response = requests.get(self.status_url, timeout=5)
            if response.status_code == 200:
                return True, response.json()
            else:
                return False, {"error": f"HTTP {response.status_code}"}
        except requests.exceptions.RequestException as e:
            return False, {"error": str(e)}
    
    def log_system_info(self):
        """Log basic system information"""
        try:
            import psutil
            cpu_percent = psutil.cpu_percent(interval=1)
            memory = psutil.virtual_memory()
            disk = psutil.disk_usage('/')
            
            logger.info(f"System Info - CPU: {cpu_percent}%, "
                       f"Memory: {memory.percent}%, "
                       f"Disk: {disk.percent}%")
        except ImportError:
            logger.warning("psutil not available, skipping system monitoring")
    
    def monitor(self, interval=60):
        """Continuous monitoring"""
        logger.info(f"Starting monitoring of {self.base_url}")
        logger.info(f"Monitoring interval: {interval} seconds")
        
        consecutive_failures = 0
        max_failures = 3
        
        while True:
            timestamp = datetime.now().isoformat()
            
            # Check health
            health_ok, health_data = self.check_health()
            if health_ok:
                consecutive_failures = 0
                logger.info(f"[{timestamp}] Health: OK - {health_data.get('status', 'unknown')}")
                
                # Check detailed status
                status_ok, status_data = self.check_status()
                if status_ok:
                    components = status_data.get('components', {})
                    logger.info(f"[{timestamp}] Components: {components}")
                    
                    # Log system info every 10 minutes
                    if int(time.time() - self.start_time) % 600 < interval:
                        self.log_system_info()
                else:
                    logger.warning(f"[{timestamp}] Status check failed: {status_data}")
            else:
                consecutive_failures += 1
                logger.error(f"[{timestamp}] Health: FAILED ({consecutive_failures}/{max_failures}) - {health_data}")
                
                if consecutive_failures >= max_failures:
                    logger.critical(f"[{timestamp}] Service appears to be down after {max_failures} consecutive failures")
                    # You could add notification logic here (email, SMS, etc.)
            
            time.sleep(interval)

if __name__ == "__main__":
    import sys
    
    # Create logs directory
    Path("logs").mkdir(exist_ok=True)
    
    base_url = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:7860"
    interval = int(sys.argv[2]) if len(sys.argv) > 2 else 60
    
    monitor = VoiceAssistantMonitor(base_url)
    monitor.monitor(interval)
