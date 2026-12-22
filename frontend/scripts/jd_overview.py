"""从本地固定样本重建经营概览，只向前端发布汇总值。"""
import csv
import json
from collections import defaultdict
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT.parent / 'data/jd/raw'


def records(name):
    with (RAW / f'JD_{name}_data.csv').open(encoding='utf-8-sig', newline='') as f:
        yield from csv.DictReader(f)


class Bucket:
    def __init__(self):
        self.orders = set()
        self.buyers = set()
        self.sales = Decimal(0)
        self.groups = [defaultdict(Decimal) for _ in range(3)]

    def add(self, row, amount, groups):
        self.orders.add(row['order_ID'])
        self.buyers.add(row['user_ID'])
        self.sales += amount
        for totals, label in zip(self.groups, groups):
            totals[label] += amount

    def metrics(self):
        return [round(float(self.sales), 2), len(self.orders),
                round(float(self.sales / len(self.orders)), 2), len(self.buyers)]


def main():
    users = {u['user_ID']: (u['plus'], u['city_level']) for u in records('user')}
    spans = [(1, 31), (5, 11), (12, 18), (19, 25)]
    periods = {span: Bucket() for span in spans}
    days = defaultdict(Bucket)
    # 每个区间独立去重，避免把每天的用户数相加。
    for count, row in enumerate(records('order'), 1):
        assert row['order_date'].startswith('2018-03-')
        day = int(row['order_date'][-2:])
        amount = Decimal(row['quantity']) * Decimal(row['final_unit_price'])
        plus, city = users[row['user_ID']]
        labels = ({'1': '自营', '2': '第三方'}.get(row['type'], '未知'),
                  {'1': 'PLUS', '0': '非 PLUS'}.get(plus, '未知'),
                  city + ' 级' if city in ('1','2','3','4','5') else '未知')
        days[day].add(row, amount, labels)
        for (start, end), bucket in periods.items():
            if start <= day <= end:
                bucket.add(row, amount, labels)
    month = periods[1, 31].metrics()
    assert count == 549989 and month[:2] == [45538530.79, 486928] and month[3] == 454897
    output = []
    for (start, end), b in periods.items():
        assert all(abs(sum(g.values()) - b.sales) < Decimal('0.001') for g in b.groups)
        output.append(dict(start=start, end=end, metrics=b.metrics(),
                           daily=[days[i].metrics() for i in range(start, end+1)],
                           groups=[sorted([(k, round(float(v), 2)) for k, v in g.items()],
                                          key=lambda pair: -pair[1]) for g in b.groups]))
    print(month, output[0]['groups'])
    (ROOT / 'src/jdOverview.json').write_text(
        json.dumps(output, ensure_ascii=False, indent=2), encoding='utf8')


if __name__ == '__main__':
    main()
