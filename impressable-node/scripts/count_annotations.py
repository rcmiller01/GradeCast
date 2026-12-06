import sqlite3
import json

db_path = r'C:\Users\rober\AppData\Local\label-studio\label-studio\label_studio.sqlite3'
conn = sqlite3.connect(db_path)
cursor = conn.cursor()

# Count total tasks
cursor.execute('SELECT COUNT(*) FROM task WHERE project_id=1')
total_tasks = cursor.fetchone()[0]

# Count completed tasks (tasks with annotations)
cursor.execute('SELECT COUNT(DISTINCT task_id) FROM task_completion WHERE project_id=1')
completed_tasks = cursor.fetchone()[0]

# Get all completions to count bboxes
cursor.execute('SELECT result FROM task_completion WHERE project_id=1')
completions = cursor.fetchall()

total_bboxes = 0
defect_counts = {}

for completion in completions:
    if completion[0]:
        try:
            result = json.loads(completion[0])
            for item in result:
                if item.get('type') == 'rectanglelabels':
                    total_bboxes += 1
                    # Count by defect type
                    for label in item.get('value', {}).get('rectanglelabels', []):
                        defect_counts[label] = defect_counts.get(label, 0) + 1
        except:
            pass

print(f"Total images: {total_tasks}")
print(f"Completed images: {completed_tasks}")
print(f"Total defect annotations (bboxes): {total_bboxes}")
print(f"\nDefect breakdown:")
for defect, count in sorted(defect_counts.items(), key=lambda x: x[1], reverse=True):
    print(f"  {defect}: {count}")

conn.close()
