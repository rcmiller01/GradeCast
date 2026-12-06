from pathlib import Path
train = Path('data/kaggle_covers/train')
test = Path('data/kaggle_covers/test')
t1 = set(d.name for d in train.iterdir() if d.is_dir())
t2 = set(d.name for d in test.iterdir() if d.is_dir())
print(f'Train: {len(t1)} classes')
print(f'Test: {len(t2)} classes')
only_train = t1 - t2
only_test = t2 - t1
if only_train:
    print(f'Only in train ({len(only_train)}): {only_train}')
if only_test:
    print(f'Only in test ({len(only_test)}): {only_test}')
if t1 == t2:
    print('Perfect match!')
