import asyncio
from concurrent.futures import ThreadPoolExecutor

from temporalio.client import Client
from temporalio.worker import Worker

from workflow import ClaimAdjudicationWorkflow, run_z3_verification_activity

TASK_QUEUE = "vericlaim-queue"


async def main() -> None:
    client = await Client.connect("localhost:7233")

    with ThreadPoolExecutor(max_workers=4) as executor:
        worker = Worker(
            client,
            task_queue=TASK_QUEUE,
            workflows=[ClaimAdjudicationWorkflow],
            activities=[run_z3_verification_activity],
            activity_executor=executor,
        )

        print(f"VeriClaim Temporal Worker running on task queue '{TASK_QUEUE}'...")
        await worker.run()


if __name__ == "__main__":
    asyncio.run(main())


    