import unittest
from pathlib import Path

from fastapi.testclient import TestClient

import main

PROJECT_ROOT = Path(__file__).resolve().parents[1]


class AppTestCase(unittest.TestCase):
    def setUp(self) -> None:
        main.manager.rooms.clear()
        main.manager.connection_rooms.clear()
        self.client = TestClient(main.app)

    def tearDown(self) -> None:
        self.client.close()

    def test_index_page_loads(self) -> None:
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn("<title>Sharing Board</title>", response.text)
        self.assertIn("<h2>Sharing Board</h2>", response.text)
        self.assertIn("文件传输", response.text)
        self.assertIn('aria-label="分享房间"', response.text)
        self.assertIn("复制邀请链接", response.text)

    def test_qr_is_generated_in_browser_without_server_api(self) -> None:
        response = self.client.get("/")
        script = (PROJECT_ROOT / "static" / "script.js").read_text(encoding="utf-8")
        requirements = (PROJECT_ROOT / "requirements.txt").read_text(encoding="utf-8")
        self.assertIn('/static/vendor/qrcode.js?v=1.4.4', response.text)
        self.assertIn('const qr = qrcode(0, "M");', script)
        self.assertNotIn('fetch("/api/qr"', script)
        self.assertNotIn("qrcode>=", requirements)
        self.assertEqual(
            self.client.post("/api/qr", json={"data": "secret-invite-link"}).status_code,
            404,
        )

    def test_readme_documents_security_and_resume_boundaries(self) -> None:
        readme = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("邀请二维码在浏览器本地生成", readme)
        self.assertIn("最近一次文件的加密分片", readme)
        self.assertIn("自动续传仅适用于原发送页面仍然打开", readme)
        self.assertIn("单文件大小上限为 `128 MB`", readme)

    def test_room_isolation_and_last_payload_sync(self) -> None:
        payload = {
            "kind": "text",
            "iv": "aXY=",
            "data": "ZGF0YQ==",
            "sender_iv": "c2VuZGVyLWl2",
            "sender_data": "c2VuZGVyLWRhdGE=",
        }

        with self.client.websocket_connect("/ws") as sender, self.client.websocket_connect("/ws") as receiver:
            sender.send_json({"type": "join", "room": "alpha"})
            joined = sender.receive_json()
            self.assertEqual(joined["type"], "joined")
            self.assertFalse(joined["has_text"])
            self.assertFalse(joined["has_file"])

            receiver.send_json({"type": "join", "room": "alpha"})
            joined = receiver.receive_json()
            self.assertEqual(joined["type"], "joined")
            self.assertFalse(joined["has_text"])
            self.assertFalse(joined["has_file"])

            sender.send_json({"type": "payload", "payload": payload})
            broadcast = receiver.receive_json()
            self.assertEqual(broadcast["type"], "payload")
            self.assertEqual(broadcast["payload"], payload)

        with self.client.websocket_connect("/ws") as late_alpha:
            late_alpha.send_json({"type": "join", "room": "alpha"})
            joined = late_alpha.receive_json()
            self.assertTrue(joined["has_text"])
            self.assertFalse(joined["has_file"])
            cached_payload = late_alpha.receive_json()
            self.assertEqual(cached_payload["payload"], payload)

    def test_file_transfer_replay_and_status(self) -> None:
        sender_manifest = {
            "type": "file_manifest",
            "transfer_id": "file-123",
            "upload_token": "upload-abc",
            "total_chunks": 2,
            "total_size": 12,
            "chunk_size": 6,
            "meta_iv": "bWV0YS1pdg==",
            "meta_data": "bWV0YS1kYXRh",
        }
        replay_manifest = {
            "type": "file_manifest",
            "transfer_id": "file-123",
            "total_chunks": 2,
            "total_size": 12,
            "chunk_size": 6,
            "meta_iv": "bWV0YS1pdg==",
            "meta_data": "bWV0YS1kYXRh",
        }
        chunk_one = {
            "type": "file_chunk",
            "transfer_id": "file-123",
            "upload_token": "upload-abc",
            "index": 0,
            "iv": "aXYtMA==",
            "data": "Y2h1bmstMA==",
        }
        replay_chunk_one = {
            "type": "file_chunk",
            "transfer_id": "file-123",
            "index": 0,
            "iv": "aXYtMA==",
            "data": "Y2h1bmstMA==",
        }
        chunk_two = {
            "type": "file_chunk",
            "transfer_id": "file-123",
            "upload_token": "upload-abc",
            "index": 1,
            "iv": "aXYtMQ==",
            "data": "Y2h1bmstMQ==",
        }
        replay_chunk_two = {
            "type": "file_chunk",
            "transfer_id": "file-123",
            "index": 1,
            "iv": "aXYtMQ==",
            "data": "Y2h1bmstMQ==",
        }

        with self.client.websocket_connect("/ws") as sender, self.client.websocket_connect("/ws") as receiver:
            sender.send_json({"type": "join", "room": "files"})
            sender.receive_json()

            receiver.send_json({"type": "join", "room": "files"})
            receiver.receive_json()

            sender.send_json(sender_manifest)
            self.assertEqual(receiver.receive_json(), replay_manifest)
            status = receiver.receive_json()
            self.assertEqual(status["type"], "file_status")
            self.assertEqual(status["status"], "uploading")
            self.assertEqual(status["received_chunks"], 0)

            sender.send_json(chunk_one)
            self.assertEqual(receiver.receive_json(), replay_chunk_one)
            status = receiver.receive_json()
            self.assertEqual(status["status"], "uploading")
            self.assertEqual(status["received_chunks"], 1)

            sender.send_json(chunk_two)
            self.assertEqual(receiver.receive_json(), replay_chunk_two)
            status = receiver.receive_json()
            self.assertEqual(status["status"], "completed")
            self.assertEqual(status["received_chunks"], 2)

        with self.client.websocket_connect("/ws") as late_joiner:
            late_joiner.send_json({"type": "join", "room": "files"})
            joined = late_joiner.receive_json()
            self.assertFalse(joined["has_text"])
            self.assertTrue(joined["has_file"])
            self.assertEqual(late_joiner.receive_json(), replay_manifest)
            self.assertEqual(late_joiner.receive_json(), replay_chunk_one)
            self.assertEqual(late_joiner.receive_json(), replay_chunk_two)
            replayed_status = late_joiner.receive_json()
            self.assertEqual(replayed_status["type"], "file_status")
            self.assertEqual(replayed_status["status"], "completed")

    def test_file_transfer_broadcasts_to_two_receiving_devices(self) -> None:
        manifest = {
            "type": "file_manifest",
            "transfer_id": "file-three-devices",
            "upload_token": "upload-three-devices",
            "total_chunks": 1,
            "total_size": 6,
            "chunk_size": 6,
            "meta_iv": "bWV0YS1pdg==",
            "meta_data": "bWV0YS1kYXRh",
        }
        replay_manifest = {key: value for key, value in manifest.items() if key != "upload_token"}
        chunk = {
            "type": "file_chunk",
            "transfer_id": "file-three-devices",
            "upload_token": "upload-three-devices",
            "index": 0,
            "iv": "aXYtMA==",
            "data": "Y2h1bmstMA==",
        }
        replay_chunk = {key: value for key, value in chunk.items() if key != "upload_token"}

        with (
            self.client.websocket_connect("/ws") as sender,
            self.client.websocket_connect("/ws") as receiver_one,
            self.client.websocket_connect("/ws") as receiver_two,
        ):
            for connection in (sender, receiver_one, receiver_two):
                connection.send_json({"type": "join", "room": "three-devices"})
                self.assertEqual(connection.receive_json()["type"], "joined")

            sender.send_json(manifest)
            for receiver in (receiver_one, receiver_two):
                self.assertEqual(receiver.receive_json(), replay_manifest)
                self.assertEqual(receiver.receive_json()["status"], "uploading")

            sender.send_json(chunk)
            for receiver in (receiver_one, receiver_two):
                self.assertEqual(receiver.receive_json(), replay_chunk)
                completed = receiver.receive_json()
                self.assertEqual(completed["status"], "completed")
                self.assertEqual(completed["received_chunks"], 1)

    def test_receiver_download_notice_updates_sender_only(self) -> None:
        manifest = {
            "type": "file_manifest",
            "transfer_id": "file-download-notice",
            "upload_token": "upload-download-notice",
            "total_chunks": 1,
            "total_size": 6,
            "chunk_size": 6,
            "meta_iv": "bWV0YS1pdg==",
            "meta_data": "bWV0YS1kYXRh",
        }
        chunk = {
            "type": "file_chunk",
            "transfer_id": "file-download-notice",
            "upload_token": "upload-download-notice",
            "index": 0,
            "iv": "aXYtMA==",
            "data": "Y2h1bmstMA==",
        }

        with self.client.websocket_connect("/ws") as sender, self.client.websocket_connect("/ws") as receiver:
            sender.send_json({"type": "join", "room": "download-notice"})
            self.assertEqual(sender.receive_json()["type"], "joined")
            receiver.send_json({"type": "join", "room": "download-notice"})
            self.assertEqual(receiver.receive_json()["type"], "joined")

            sender.send_json(manifest)
            self.assertEqual(receiver.receive_json()["type"], "file_manifest")
            self.assertEqual(sender.receive_json()["status"], "uploading")
            self.assertEqual(receiver.receive_json()["status"], "uploading")

            sender.send_json(chunk)
            self.assertEqual(receiver.receive_json()["type"], "file_chunk")
            self.assertEqual(sender.receive_json()["status"], "completed")
            self.assertEqual(receiver.receive_json()["status"], "completed")

            receiver.send_json({"type": "file_downloaded", "transfer_id": "file-download-notice"})
            download_notice = sender.receive_json()
            self.assertEqual(download_notice["type"], "file_downloaded")
            self.assertEqual(download_notice["transfer_id"], "file-download-notice")

    def test_file_resume_state_after_disconnect(self) -> None:
        manifest = {
            "type": "file_manifest",
            "transfer_id": "file-456",
            "upload_token": "resume-token",
            "total_chunks": 3,
            "total_size": 18,
            "chunk_size": 6,
            "meta_iv": "bWV0YS1pdg==",
            "meta_data": "bWV0YS1kYXRh",
        }
        chunk_zero = {
            "type": "file_chunk",
            "transfer_id": "file-456",
            "upload_token": "resume-token",
            "index": 0,
            "iv": "aXYtMA==",
            "data": "Y2h1bmstMA==",
        }
        chunk_one = {
            "type": "file_chunk",
            "transfer_id": "file-456",
            "upload_token": "resume-token",
            "index": 1,
            "iv": "aXYtMQ==",
            "data": "Y2h1bmstMQ==",
        }

        sender = self.client.websocket_connect("/ws")
        receiver = self.client.websocket_connect("/ws")
        sender.__enter__()
        receiver.__enter__()
        try:
            sender.send_json({"type": "join", "room": "resume-room"})
            sender.receive_json()

            receiver.send_json({"type": "join", "room": "resume-room"})
            receiver.receive_json()

            sender.send_json(manifest)
            receiver.receive_json()
            receiver.receive_json()

            sender.send_json(chunk_zero)
            receiver.receive_json()
            receiver.receive_json()

            sender.__exit__(None, None, None)
            interrupted = receiver.receive_json()
            self.assertEqual(interrupted["type"], "file_status")
            self.assertEqual(interrupted["status"], "interrupted")

            with self.client.websocket_connect("/ws") as resumed_sender:
                resumed_sender.send_json({"type": "join", "room": "resume-room"})
                joined = resumed_sender.receive_json()
                self.assertTrue(joined["has_file"])
                self.assertEqual(resumed_sender.receive_json()["type"], "file_manifest")
                self.assertEqual(resumed_sender.receive_json()["type"], "file_chunk")
                replay_status = resumed_sender.receive_json()
                self.assertEqual(replay_status["status"], "interrupted")

                resumed_sender.send_json(
                    {
                        "type": "file_resume_request",
                        "transfer_id": "file-456",
                        "upload_token": "resume-token",
                    }
                )
                resumed_sender_status = resumed_sender.receive_json()
                self.assertEqual(resumed_sender_status["type"], "file_status")
                self.assertEqual(resumed_sender_status["status"], "resuming")

                resume_state = resumed_sender.receive_json()
                self.assertEqual(resume_state["type"], "file_resume_state")
                self.assertEqual(resume_state["missing_indexes"], [1, 2])

                resume_notice = receiver.receive_json()
                self.assertEqual(resume_notice["type"], "file_status")
                self.assertEqual(resume_notice["status"], "resuming")

                resumed_sender.send_json(chunk_one)
                self.assertEqual(receiver.receive_json()["type"], "file_chunk")
                progress_status = receiver.receive_json()
                self.assertEqual(progress_status["type"], "file_status")
                self.assertEqual(progress_status["status"], "uploading")
        finally:
            receiver.__exit__(None, None, None)

    def test_payload_requires_join(self) -> None:
        with self.client.websocket_connect("/ws") as websocket:
            websocket.send_json(
                {
                    "type": "payload",
                    "payload": {"kind": "text", "iv": "aXY=", "data": "ZGF0YQ=="},
                }
            )
            response = websocket.receive_json()
            self.assertEqual(response["type"], "error")
            self.assertTrue(response["message"])


if __name__ == "__main__":
    unittest.main()
