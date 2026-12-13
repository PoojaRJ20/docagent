from openai import OpenAI
from app import config

client = OpenAI(base_url=config.NIM_BASE_URL, api_key=config.NIM_API_KEY, timeout=60)
ids = sorted(m.id for m in client.models.list().data)
print(f"{len(ids)} models available. Currently configured: {config.NIM_MODEL}")
for i in ids:
    print(i)
    