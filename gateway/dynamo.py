import hashlib
import json
import secrets
import threading
import time
from contextlib import contextmanager

from .store import BindingStore, GatewayState


class DynamoLedger(BindingStore):
    def __init__(self, table, client, clock=time.time):
        self.table = table
        self.client = client
        self.clock = clock

    def binding_key(self):
        return {"TableName": self.table, "Key": {"pk": {"S": "gw:binding"}}}

    def call(self, method, **kwargs):
        try:
            return getattr(self.client, method)(**kwargs)
        except Exception as error:
            raise OSError("Gateway storage is unavailable or busy. Retry the request.") from error

    @contextmanager
    def transaction(self, message_id=None):
        owner = {"S": secrets.token_hex(16)}
        now = int(self.clock())
        lease = 120
        row = self.call(
            "update_item", **self.binding_key(),
            UpdateExpression="SET lease_owner=:owner, lease_until=:until",
            ConditionExpression="attribute_not_exists(lease_owner) OR lease_until < :now",
            ExpressionAttributeValues={":owner": owner, ":until": {"N": str(now + lease)}, ":now": {"N": str(now)}},
            ReturnValues="ALL_NEW",
        )["Attributes"]
        finished = threading.Event()
        lost = threading.Event()

        def renew():
            while not finished.wait(lease / 3):
                try:
                    self.call("update_item", **self.binding_key(), UpdateExpression="SET lease_until=:until",
                              ConditionExpression="lease_owner=:owner", ExpressionAttributeValues={
                                  ":owner": owner, ":until": {"N": str(int(self.clock()) + lease)}})
                except OSError:
                    lost.set()
                    return

        def check():
            if lost.is_set():
                raise OSError("Gateway storage lease was interrupted.")
            active = self.call("get_item", **self.binding_key(), ConsistentRead=True,
                               ProjectionExpression="lease_owner,lease_until").get("Item", {})
            if active.get("lease_owner") != owner or int(active.get("lease_until", {}).get("N", 0)) <= self.clock():
                raise OSError("Gateway storage lease expired.")

        thread = threading.Thread(target=renew, daemon=True)
        thread.start()
        try:
            binding = json.loads(row.get("record", {"S": '{"generation":0}'})["S"])
            delivery = None
            if message_id is not None:
                pk = {"S": "gw:delivery:" + hashlib.sha256(message_id.encode()).hexdigest()}
                item = self.call("get_item", TableName=self.table, Key={"pk": pk}, ConsistentRead=True).get("Item")
                if item:
                    delivery = json.loads(item["record"]["S"])
            state = GatewayState(binding, delivery.copy() if delivery else None, check)
            yield state
            check()
            writes = [{"Update": {
                **self.binding_key(), "UpdateExpression": "SET #r=:record REMOVE lease_owner,lease_until",
                "ConditionExpression": "lease_owner=:owner", "ExpressionAttributeNames": {"#r": "record"},
                "ExpressionAttributeValues": {":owner": owner, ":record": {"S": json.dumps(state.binding)}},
            }}]
            if message_id is not None and state.delivery != delivery:
                writes.append({"Put": {"TableName": self.table, "Item": {
                    "pk": pk, "record": {"S": json.dumps(state.delivery)}
                }}})
            self.call("transact_write_items", TransactItems=writes, ClientRequestToken=owner["S"])
        except BaseException:
            try:
                self.call("update_item", **self.binding_key(), UpdateExpression="REMOVE lease_owner,lease_until",
                          ConditionExpression="lease_owner=:owner", ExpressionAttributeValues={":owner": owner})
            except OSError:
                pass
            raise
        finally:
            finished.set()
            thread.join()
