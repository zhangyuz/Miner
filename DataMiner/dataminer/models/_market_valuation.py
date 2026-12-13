from datetime import datetime

from mongoengine import BooleanField, ComplexDateTimeField, Document, FloatField, StringField


class MarketPe(Document):
    '''Market PE Ratio Document Model.
    This model represents the Price-to-Earnings (PE) ratio for a specific market index on a given date.
    It is used to store and retrieve PE ratio bars from the database.'''
    idx = StringField(required=True)
    trade_date = ComplexDateTimeField(required=True)
    pe = FloatField(required=True)
    yoy_change = FloatField(default=0.0)
    # 'gurufocus': published by the source; 'derived': inferred from the index close and the latest source value
    source = StringField(choices=('gurufocus', 'derived'), default='gurufocus')
    # False for a source value dated on a non-trading day: kept as an anchor, never shown
    in_series = BooleanField(default=True)
    meta = {
        'ordering': ['trade_date', 'idx'],
        'index_background': True,
        'auto_create_index': True,
        'auto_create_index_on_save': False,
        'indexes': [
            {'fields': ['idx', 'trade_date'], 'unique': True}
        ]
    }

    @classmethod
    def series(cls, idx: str, start: datetime, end: datetime):
        '''The PE series shown to users: one document per trading day, ordered by date.'''
        return cls.objects(idx=idx, trade_date__gte=start, trade_date__lte=end,
                           in_series__ne=False).order_by('trade_date')
