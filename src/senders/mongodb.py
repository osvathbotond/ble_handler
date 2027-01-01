from pymongo import MongoClient

from decoders._abc import Reading
from senders._abc import Batch, Sender, batch_records
from utils.plugin_manager import register_sender


@register_sender("mongodb")
class MongoDBSender(Sender):
    def setup(self, config: dict) -> None:
        address = config["address"]
        port = config["port"]
        username = config["username"]
        password = config["password"]
        database = config["database"]
        collection = config["collection"]

        self.client = MongoClient(
            f"mongodb://{username}:{password}@{address}:{port}/", timeoutMS=10_000
        )
        self.database = self.client[database]
        self.collection = self.database[collection]

    def teardown(self) -> None:
        self.client.close()

    def send_message(self, name: str, _: dict, reading: Reading) -> None:
        self.collection.insert_one(reading.to_json(name))

    def send_batch(self, batch: Batch) -> None:
        # PyMongo adds _id to each document in place.
        documents = list(
            batch_records(batch, lambda name, _, reading: reading.to_json(name).copy())
        )
        if documents:
            self.collection.insert_many(documents, ordered=False)
