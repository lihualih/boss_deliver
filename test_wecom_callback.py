#!/usr/bin/env python3
"""测试企业微信回调端点是否正常工作。"""
import hashlib
import random
import time
import httpx

BASE_URL = "http://localhost:8000"
TOKEN = "4QmeCsCDL3pmaJLNhi6F"
AES_KEY = "tol4gyOKGDvlkjTqh2Oc7ul2fa1jYAMyv8e95gsApnm"
CORP_ID = "ww0402a737f935335f"


def test_callback():
    from wecom_bot import WeComCrypto

    crypto = WeComCrypto(TOKEN, AES_KEY, CORP_ID)

    # 模拟企业微信 URL 验证请求
    echostr = "verify_" + str(random.randint(100000, 999999))
    encrypted = crypto.encrypt(echostr)
    ts = str(int(time.time()))
    nonce = str(random.randint(100000, 999999))
    sig = crypto.generate_signature(ts, nonce, encrypted)

    print(f"[测试] 发送 URL 验证请求...")
    print(f"  echostr: {echostr}")
    print(f"  signature: {sig}")

    try:
        resp = httpx.get(
            f"{BASE_URL}/api/wecom/callback",
            params={
                "msg_signature": sig,
                "timestamp": ts,
                "nonce": nonce,
                "echostr": encrypted,
            },
            timeout=10,
        )
        print(f"  状态码: {resp.status_code}")
        print(f"  响应: {resp.text}")

        if resp.status_code == 200 and resp.text == echostr:
            print("[OK] URL 验证通过！端点工作正常。")
            return True
        else:
            print("[FAIL] 验证失败，响应不匹配。")
            return False
    except httpx.ConnectError:
        print("[FAIL] 无法连接到服务器，请确认 boss_app.py 正在运行。")
        return False
    except Exception as e:
        print(f"[FAIL] 请求异常: {e}")
        return False


def test_tunnel(tunnel_url: str):
    """测试隧道是否能访问到服务。"""
    from wecom_bot import WeComCrypto

    crypto = WeComCrypto(TOKEN, AES_KEY, CORP_ID)

    echostr = "tunnel_test_" + str(random.randint(100000, 999999))
    encrypted = crypto.encrypt(echostr)
    ts = str(int(time.time()))
    nonce = str(random.randint(100000, 999999))
    sig = crypto.generate_signature(ts, nonce, encrypted)

    url = f"{tunnel_url}/api/wecom/callback"
    print(f"\n[测试] 通过隧道访问: {url}")

    try:
        resp = httpx.get(
            url,
            params={
                "msg_signature": sig,
                "timestamp": ts,
                "nonce": nonce,
                "echostr": encrypted,
            },
            timeout=15,
            follow_redirects=True,
        )
        print(f"  状态码: {resp.status_code}")
        print(f"  响应: {resp.text[:200]}")

        if resp.status_code == 200 and resp.text == echostr:
            print("[OK] 隧道验证通过！可以去企业微信后台填这个URL了。")
            return True
        else:
            print("[FAIL] 隧道验证失败。")
            return False
    except Exception as e:
        print(f"[FAIL] 隧道请求异常: {e}")
        return False


if __name__ == "__main__":
    print("=" * 50)
    print("企业微信回调端点测试")
    print("=" * 50)

    # 测试1: 本地访问
    ok = test_callback()

    # 测试2: 如果有隧道URL，测试隧道
    import sys
    if len(sys.argv) > 1:
        tunnel_url = sys.argv[1].rstrip("/")
        test_tunnel(tunnel_url)
    elif ok:
        print("\n提示: 启动隧道后，运行以下命令测试隧道:")
        print("  python test_wecom_callback.py https://你的隧道地址.lhr.life")
