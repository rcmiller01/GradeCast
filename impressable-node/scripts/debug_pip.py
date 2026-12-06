
try:
    with open('pip_pypi_versions.txt', 'r', encoding='utf-16') as f:
        content = f.read()
    
    print("--- CONTENT START ---")
    print(content[:4000])
    print("--- CONTENT END ---")
except Exception as e:
    print(f"Error: {e}")
