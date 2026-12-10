import json

from roleradar.main import app

print(json.dumps(app.openapi(), indent=2))
