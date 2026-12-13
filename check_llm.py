from app import config, llm_client

print("mock mode:", config.USE_MOCK_LLM, "| model:", config.NIM_MODEL, "| key set:", bool(config.NIM_API_KEY))
print(llm_client.chat("You are terse.", "Say hello in 3 words."))