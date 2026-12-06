import requests
import os

# Create a dummy image
with open("test_upload.jpg", "wb") as f:
    f.write(os.urandom(1024))

url = "http://localhost:5030/grading/upload"
files = {'file': ('test_upload.jpg', open('test_upload.jpg', 'rb'), 'image/jpeg')}
data = {'comic_id': 'test-comic-001', 'view': 'front_cover'}

try:
    # Note: This requires the server to be running. 
    # Since we can't easily start the server in background and keep it running for this script in this environment without blocking,
    # we might just check if the file was created correctly and the code imports fine.
    # But let's try to run it if the user has the server running?
    # Actually, I should probably just run a unit test style check or rely on the user to run the server.
    # For now, I'll just print what I would do.
    print(f"Would POST to {url} with data {data}")
    # response = requests.post(url, files=files, data=data)
    # print(response.json())
except Exception as e:
    print(f"Failed: {e}")
finally:
    if os.path.exists("test_upload.jpg"):
        os.remove("test_upload.jpg")
