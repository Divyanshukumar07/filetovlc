#!/usr/bin/env bash

# 1. Install your Python requirements
pip install --upgrade -r requirements.txt
pip install --upgrade yt-dlp requests deno yt-dlp-ejs

# 2. Download ffmpeg
echo "Downloading ffmpeg..."
wget -q https://johnvansickle.com/ffmpeg/releases/ffmpeg-release-amd64-static.tar.xz
tar -xf ffmpeg-release-amd64-static.tar.xz
cp ffmpeg-*-static/ffmpeg .
cp ffmpeg-*-static/ffprobe .

# 3. Download aria2c
echo "Downloading aria2c..."
wget -q https://github.com/P3TERX/Aria2-Pro-Core/releases/download/1.36.0_2021.08.22/aria2-1.36.0-static-linux-amd64.tar.gz
tar -xzf aria2-1.36.0-static-linux-amd64.tar.gz
chmod +x aria2c

# 4. Download 7-Zip (from GitHub mirror to bypass IP blocks)
echo "Downloading 7-Zip..."
wget -qO 7z.tar.xz https://github.com/ip7z/7zip/releases/download/24.05/7z2405-linux-x64.tar.xz
tar -xf 7z.tar.xz 7zz
chmod +x 7zz
rm 7z.tar.xz

echo "Build complete!"
