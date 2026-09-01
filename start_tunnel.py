#!/usr/bin/env python3
"""
启动 cloudflared 隧道并自动更新企业微信回调 URL。
用法: python start_tunnel.py [--port 8010]
"""

import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path

import httpx

from boss_state import get_setting

CLOUDFLARED = r"C:\Users\19617\miniconda3\Scripts\cloudflared.exe"
WECOM_API = "https://qyapi.weixin.qq.com/cgi-bin"


def get_access_token(corp_id: str, corp_secret: str) -> str:
    """获取企业微信 access_token。"""
    resp = httpx.get(
        f"{WECOM_API}/gettoken",
        params={"corpid": corp_id, "corpsecret": corp_secret},
        timeout=10,
    )
    data = resp.json()
    if data.get("errcode", 0) != 0:
        raise RuntimeError(f"获取 access_token 失败: {data}")
    return data["access_token"]


def update_wecom_callback(access_token: str, callback_url: str, token: str, encoding_aes_key: str, agent_id: str) -> bool:
    """更新企业微信应用的回调 URL。"""
    resp = httpx.post(
        f"{WECOM_API}/agent/set",
        params={"access_token": access_token},
        json={
            "agentid": int(agent_id),
            "url": callback_url,
            "token": token,
            "encoding_aes_key": encoding_aes_key,
        },
        timeout=10,
    )
    data = resp.json()
    if data.get("errcode", 0) == 0:
        return True
    print(f"  ⚠️ 更新回调 URL 失败: {data}")
    return False


def start_tunnel(port: int):
    """启动 cloudflared 隧道并自动更新企微回调。"""
    # 读取企微配置
    corp_id = get_setting("wecom_corpid", "")
    corp_secret = get_setting("wecom_corpsecret", "")
    agent_id = get_setting("wecom_agentid", "")
    wecom_token = get_setting("wecom_token", "")
    aes_key = get_setting("wecom_encoding_aes_key", "")

    wecom_ok = all([corp_id, corp_secret, agent_id, wecom_token, aes_key])
    if not wecom_ok:
        print("⚠️ 企业微信配置不完整，隧道启动后不会自动更新回调 URL")
        print("   需要配置: wecom_corpid, wecom_corpsecret, wecom_agentid, wecom_token, wecom_encoding_aes_key")

    # 启动 cloudflared
    cmd = [CLOUDFLARED, "tunnel", "--url", f"http://localhost:{port}"]
    print(f"🚀 启动隧道: {' '.join(cmd)}")
    print()

    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
    )

    tunnel_url = None
    try:
        for line in proc.stdout:
            line = line.strip()
            print(line)

            # 提取隧道 URL
            if "trycloudflare.com" in line and not tunnel_url:
                match = re.search(r'(https?://[a-zA-Z0-9-]+\.trycloudflare\.com)', line)
                if match:
                    tunnel_url = match.group(1)

                if tunnel_url:
                    callback_url = f"{tunnel_url}/api/wecom/callback"
                    print()
                    print("=" * 60)
                    print(f"✅ 隧道已启动!")
                    print(f"   隧道地址: {tunnel_url}")
                    print(f"   回调 URL: {callback_url}")
                    print("=" * 60)
                    print()
                    print("📋 请复制以下 URL 到企业微信后台:")
                    print(f"   {callback_url}")
                    print()
                    print("   企业微信后台 → 应用管理 → 接收消息 → 设置API接收")
                    print("   粘贴上面的 URL，然后点击「验证」按钮")
                    print("=" * 60)

                    # 自动更新企微回调
                    if wecom_ok:
                        try:
                            print("\n📤 正在尝试自动更新企业微信回调 URL...")
                            token = get_access_token(corp_id, corp_secret)
                            if update_wecom_callback(token, callback_url, wecom_token, aes_key, agent_id):
                                print("✅ API 更新成功! 但仍需手动验证")
                            else:
                                print("⚠️ API 更新失败，请手动设置")
                        except Exception as e:
                            print(f"⚠️ API 更新异常: {e}")
                    print()

    except KeyboardInterrupt:
        print("\n🛑 隧道已停止")
        proc.terminate()
        sys.exit(0)

    proc.wait()


def main():
    parser = argparse.ArgumentParser(description="启动 cloudflared 隧道并自动更新企微回调")
    parser.add_argument("--port", type=int, default=8010, help="本地服务端口")
    args = parser.parse_args()

    if not Path(CLOUDFLARED).exists():
        print(f"❌ cloudflared 未找到: {CLOUDFLARED}")
        sys.exit(1)

    start_tunnel(args.port)


if __name__ == "__main__":
    main()
