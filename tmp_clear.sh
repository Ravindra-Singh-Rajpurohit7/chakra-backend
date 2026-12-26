#!/bin/sh

# Clean up old preview files
matchdir="/media_files/preview"
find "$matchdir" -mtime +1 -type f -delete 2>/dev/null

# Clean up Chakra temporary files/directories in /tmp older than 1 day
find /tmp -maxdepth 1 -name "chakra_*" -mtime +1 -type d -exec rm -rf {} + 2>/dev/null

# Clean up known zip extract patterns inside Chakra temp directories only
find /tmp -maxdepth 2 -path "/tmp/chakra_*/*" \( -name "_next" -o -name "wp-content" -o -name "bower_components" -o -name "conference-master" \) -mtime +2 -type d -exec rm -rf {} + 2>/dev/null

# Clean up orphaned zip files older than 1 day
find /tmp -maxdepth 1 -name "chakra_*.zip" -mtime +1 -type f -delete 2>/dev/null
