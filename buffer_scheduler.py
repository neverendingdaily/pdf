#!/usr/bin/env python3
"""
Buffer CSV Scheduler
CSVファイルからBufferに予約投稿を自動登録するスクリプト
"""

import argparse
import sys
import time
from datetime import datetime, timezone

import pandas as pd
import requests
from dotenv import load_dotenv
import os

load_dotenv()

BUFFER_API_BASE = "https://api.bufferapp.com/1"
BUFFER_ACCESS_TOKEN = os.getenv("BUFFER_ACCESS_TOKEN")
BUFFER_PROFILE_ID = os.getenv("BUFFER_PROFILE_ID")

CSV_FILE = "posts.csv"
REQUEST_INTERVAL_SECONDS = 1  # API連続呼び出し間のウェイト


def validate_env() -> None:
    missing = [k for k, v in {
        "BUFFER_ACCESS_TOKEN": BUFFER_ACCESS_TOKEN,
        "BUFFER_PROFILE_ID": BUFFER_PROFILE_ID,
    }.items() if not v]
    if missing:
        print(f"[ERROR] .env に以下の環境変数が設定されていません: {', '.join(missing)}")
        sys.exit(1)


def load_csv(path: str) -> pd.DataFrame:
    try:
        df = pd.read_csv(path, dtype=str)
    except FileNotFoundError:
        print(f"[ERROR] CSVファイルが見つかりません: {path}")
        sys.exit(1)

    required_columns = {"Date", "Text"}
    missing_cols = required_columns - set(df.columns)
    if missing_cols:
        print(f"[ERROR] CSVに必須カラムがありません: {', '.join(missing_cols)}")
        sys.exit(1)

    # Media カラムが無ければ空文字で補完
    if "Media" not in df.columns:
        df["Media"] = ""

    df = df.fillna("")
    return df


def parse_scheduled_at(date_str: str) -> str:
    """
    'YYYY-MM-DD HH:MM' をBuffer APIが受け付けるISO 8601 UTC文字列に変換する。
    入力はローカルタイムとして扱い、UTCに変換する。
    """
    try:
        local_dt = datetime.strptime(date_str.strip(), "%Y-%m-%d %H:%M")
    except ValueError:
        raise ValueError(f"日付フォーマットが不正です（YYYY-MM-DD HH:MM 形式で入力してください）: '{date_str}'")

    # ローカルタイムをUTCに変換
    local_dt = local_dt.astimezone(timezone.utc)
    return local_dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def post_to_buffer(text: str, scheduled_at: str, media_url: str) -> dict:
    """Buffer updates/create.json エンドポイントに投稿する。"""
    url = f"{BUFFER_API_BASE}/updates/create.json"

    payload: dict = {
        "profile_ids[]": BUFFER_PROFILE_ID,
        "text": text,
        "scheduled_at": scheduled_at,
        "access_token": BUFFER_ACCESS_TOKEN,
    }

    if media_url:
        payload["media[link]"] = media_url
        payload["media[picture]"] = media_url

    response = requests.post(url, data=payload, timeout=30)
    return response


def handle_response(response: requests.Response, row_index: int) -> bool:
    """
    レスポンスを解析し、成功なら True、失敗なら False を返す。
    403 などキュー上限エラーは例外を送出して処理を中断する。
    """
    if response.status_code == 200:
        return True

    if response.status_code == 403:
        try:
            detail = response.json().get("message", "詳細不明")
        except Exception:
            detail = response.text
        print(
            f"\n[FATAL] Buffer APIから403エラーが返されました。\n"
            f"  原因: {detail}\n"
            f"  無料プランではキューの上限（10件）を超えると投稿できません。\n"
            f"  Bufferダッシュボードでキューを確認・削除してから再実行してください。"
        )
        raise SystemExit(1)

    try:
        detail = response.json().get("message", "詳細不明")
    except Exception:
        detail = response.text
    print(f"  [WARN] 行 {row_index}: HTTP {response.status_code} - {detail}")
    return False


def dry_run_output(row_index: int, date_str: str, scheduled_at: str, text: str, media_url: str) -> None:
    sep = "-" * 60
    print(sep)
    print(f"  [DRY-RUN] 行 {row_index}")
    print(f"  予約日時 (入力)  : {date_str}")
    print(f"  予約日時 (UTC)   : {scheduled_at}")
    print(f"  投稿テキスト     : {text}")
    if media_url:
        print(f"  メディアURL      : {media_url}")
    else:
        print(f"  メディアURL      : （なし）")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="CSVファイルからBufferに予約投稿を自動登録します。"
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="APIリクエストを送信せず、投稿内容をコンソールに出力するだけのテストモード",
    )
    args = parser.parse_args()

    if not args.dry_run:
        validate_env()

    df = load_csv(CSV_FILE)
    total = len(df)

    if args.dry_run:
        print(f"=== DRY-RUN モード（APIリクエストは送信しません）===")
        print(f"対象CSVファイル: {CSV_FILE}  /  総行数: {total}\n")
    else:
        print(f"=== Buffer予約投稿スクリプト 開始 ===")
        print(f"対象CSVファイル: {CSV_FILE}  /  総行数: {total}\n")

    success_count = 0
    fail_count = 0

    for i, row in df.iterrows():
        row_num = i + 1  # type: ignore[operator]
        date_str: str = str(row["Date"]).strip()
        text: str = str(row["Text"]).strip()
        media_url: str = str(row.get("Media", "")).strip()

        if not date_str or not text:
            print(f"  [SKIP] 行 {row_num}: Date または Text が空のためスキップします。")
            fail_count += 1
            continue

        try:
            scheduled_at = parse_scheduled_at(date_str)
        except ValueError as e:
            print(f"  [SKIP] 行 {row_num}: {e}")
            fail_count += 1
            continue

        if args.dry_run:
            dry_run_output(row_num, date_str, scheduled_at, text, media_url)
            success_count += 1
            continue

        # 実際のAPIリクエスト
        try:
            response = post_to_buffer(text, scheduled_at, media_url)
        except requests.exceptions.ConnectionError:
            print(f"  [ERROR] 行 {row_num}: ネットワークエラーが発生しました。インターネット接続を確認してください。")
            fail_count += 1
            continue
        except requests.exceptions.Timeout:
            print(f"  [ERROR] 行 {row_num}: APIリクエストがタイムアウトしました。")
            fail_count += 1
            continue

        ok = handle_response(response, row_num)
        if ok:
            print(f"  [OK]   行 {row_num}: '{date_str}' に投稿を予約しました。")
            success_count += 1
        else:
            fail_count += 1

        time.sleep(REQUEST_INTERVAL_SECONDS)

    print(f"\n=== 処理完了 ===")
    print(f"成功: {success_count} 件  /  失敗・スキップ: {fail_count} 件  /  合計: {total} 件")


if __name__ == "__main__":
    main()
