import asyncio, sys

if sys.platform == "win32":
    try:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

async def main():
    from tg_bot import run_bot
    loop = asyncio.get_running_loop()
    await loop.run_in_executor(None, run_bot)

if __name__ == "__main__":
    try: asyncio.run(main())
    except KeyboardInterrupt: print("\n[Yazan] Shutting down...")