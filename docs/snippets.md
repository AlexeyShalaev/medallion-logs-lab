# Сниппеты для слайдов

Два фрагмента ровно из кода практикума, без правок.

## Водяной знак

Под отчитывается меткой «всё, что я создал раньше, уже в хранилище», а bronze полон до самой ранней метки живых подов.

```python
def mark(self, now: datetime) -> datetime:
    """Everything this pod created before the mark is already in object storage."""
    return self.pending[0][0] if self.pending else now

def watermark(self) -> datetime | None:
    """Bronze is complete up to the minimum mark of live pods."""
    (value,) = self.conn.execute("SELECT MIN(mark) FROM pod_marks WHERE dead = 0").fetchone()
    return parse_ts(value) if value else None
```

Источник: `Pod.mark` и `FactsDB.watermark` в [lab/storage.py](../lab/storage.py).

## Когда bronze можно удалять

Час bronze удаляется, только когда его дочитали все потребители и прошёл срок хранения.

```python
def bronze_hour_removable(hour_end: datetime, read_until: dict[str, datetime],
                          now: datetime, retention: timedelta) -> bool:
    read_by_all = all(until >= hour_end for until in read_until.values())
    retention_passed = now - hour_end >= retention
    return read_by_all and retention_passed
```

Источник: `bronze_hour_removable` в [lab/pipeline.py](../lab/pipeline.py).
