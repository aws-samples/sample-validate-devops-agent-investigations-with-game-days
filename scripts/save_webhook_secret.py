#!/usr/bin/env python3
"""Store the Agent Space webhook URL and secret in AWS Secrets Manager without echoing them.

  python scripts/save_webhook_secret.py --name gameday/devops-agent-webhook
"""
import argparse
import getpass
import json
import sys

import boto3


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", default="gameday/devops-agent-webhook")
    args = ap.parse_args()
    url = input("Webhook URL: ").strip()
    secret = getpass.getpass("Webhook secret (hidden): ").strip()
    if not url.startswith("https://") or not secret:
        sys.exit("URL must start with https:// and the secret must not be empty")
    value = json.dumps({"url": url, "secret": secret})
    sm = boto3.client("secretsmanager")
    try:
        sm.create_secret(Name=args.name, SecretString=value,
                         Description="AWS DevOps Agent game-day webhook (url + HMAC secret)")
        print(f"created secret {args.name}")
    except sm.exceptions.ResourceExistsException:
        sm.put_secret_value(SecretId=args.name, SecretString=value)
        print(f"updated existing secret {args.name}")


if __name__ == "__main__":
    main()
