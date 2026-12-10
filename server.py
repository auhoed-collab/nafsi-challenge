import asyncio
import os
import random
import secrets
import time
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel

app = FastAPI(title="تحدّي الكسور العشرية - خادم المسابقة المباشرة")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
INDEX_HTML = os.path.join(BASE_DIR, "index.html")


def now_ms() -> int:
    return int(time.time() * 1000)


class CreateRoomRequest(BaseModel):
    questions: List[Dict[str, Any]]
    default_duration: int = 120
    part_title: str = 'الكسور العشرية'


class JoinRoomRequest(BaseModel):
    name: str


class TeacherActionRequest(BaseModel):
    teacher_token: str
    action: str  # update_questions | start_question | stop_early | reveal_answer | next_question | finish_round | reset_round
    questions: Optional[List[Dict[str, Any]]] = None
    duration_sec: Optional[int] = None
    override_correct_index: Optional[int] = None


class SubmitAnswerRequest(BaseModel):
    student_id: str
    question_index: int
    choice_index: int


class Room:
    def __init__(self, code: str, questions: List[Dict[str, Any]], default_duration: int, part_title: str = 'الكسور العشرية'):
        self.part_title = part_title
        self.code = code
        self.teacher_token = secrets.token_urlsafe(16)
        self.questions = questions
        self.default_duration = max(5, min(600, default_duration))
        self.phase = "lobby"  # lobby | question_open | question_closed | revealed | finished
        self.current_index = 0
        self.duration_sec = self.default_duration
        self.started_at: Optional[int] = None
        self.ends_at: Optional[int] = None
        self.students: Dict[str, Dict[str, Any]] = {}
        # answers[q_idx][student_id] = {"choice_index": int, "submitted_at": int}
        self.answers: Dict[int, Dict[str, Dict[str, Any]]] = {}
        self.timer_task: Optional[asyncio.Task] = None
        self.teacher_ws: List[WebSocket] = []
        self.student_ws: Dict[str, List[WebSocket]] = {}

    def leaderboard(self) -> List[Dict[str, Any]]:
        total = len(self.questions)
        board = [
            {
                "id": sid,
                "name": s["name"],
                "score": s["score"],
                "total": total,
            }
            for sid, s in self.students.items()
        ]
        board.sort(key=lambda x: (-x["score"], x["name"]))
        return board

    def public_question(self, include_correct: bool = False) -> Optional[Dict[str, Any]]:
        if not self.questions or self.current_index >= len(self.questions):
            return None
        q = dict(self.questions[self.current_index])
        if not include_correct:
            q.pop("correctIndex", None)
        return q

    def reveal_breakdown(self) -> Optional[Dict[str, Any]]:
        if self.phase not in ("revealed", "finished") or not self.questions:
            return None
        q_idx = self.current_index
        if q_idx >= len(self.questions):
            return None
        q = self.questions[q_idx]
        correct_idx = q.get("correctIndex", 0)
        q_answers = self.answers.get(q_idx, {})
        correct_names = []
        wrong_items = []
        unanswered_names = []
        for sid, s in self.students.items():
            ans = q_answers.get(sid)
            if ans is None:
                unanswered_names.append(s["name"])
            elif ans["choice_index"] == correct_idx:
                correct_names.append(s["name"])
            else:
                wrong_items.append({"name": s["name"], "choice_index": ans["choice_index"]})
        return {
            "correct_index": correct_idx,
            "correct_students": correct_names,
            "wrong_students": wrong_items,
            "unanswered_students": unanswered_names,
        }

    def state_for_teacher(self) -> Dict[str, Any]:
        q_answers = self.answers.get(self.current_index, {})
        return {
            "code": self.code,
            "part_title": self.part_title,
            "phase": self.phase,
            "current_index": self.current_index,
            "total_questions": len(self.questions),
            "duration_sec": self.duration_sec,
            "started_at": self.started_at,
            "ends_at": self.ends_at,
            "server_now": now_ms(),
            "question": self.public_question(include_correct=True),
            "students": [
                {"id": sid, "name": s["name"], "score": s["score"]}
                for sid, s in self.students.items()
            ],
            "answered_count": len(q_answers),
            "answered_ids": list(q_answers.keys()),
            "reveal_breakdown": self.reveal_breakdown(),
            "leaderboard": self.leaderboard(),
        }

    def state_for_student(self, student_id: Optional[str] = None) -> Dict[str, Any]:
        include_correct = self.phase in ("revealed", "finished")
        q_answers = self.answers.get(self.current_index, {})
        my_answer = None
        if student_id and student_id in q_answers:
            my_answer = q_answers[student_id]["choice_index"]
        student_obj = self.students.get(student_id) if student_id else None
        return {
            "code": self.code,
            "part_title": self.part_title,
            "phase": self.phase,
            "current_index": self.current_index,
            "total_questions": len(self.questions),
            "duration_sec": self.duration_sec,
            "started_at": self.started_at,
            "ends_at": self.ends_at,
            "server_now": now_ms(),
            "question": self.public_question(include_correct=include_correct)
            if self.phase != "lobby"
            else None,
            "my_answer": my_answer,
            "my_score": student_obj["score"] if student_obj else 0,
            "student_count": len(self.students),
            "answered_count": len(q_answers),
            "leaderboard": self.leaderboard() if self.phase == "finished" else [],
        }


ROOMS: Dict[str, Room] = {}


def generate_room_code() -> str:
    for _ in range(50):
        code = str(random.randint(1000, 9999))
        if code not in ROOMS:
            return code
    return str(random.randint(10000, 99999))


async def broadcast_room(room: Room, event_type: str = "state_update") -> None:
    t_payload = {"type": event_type, "state": room.state_for_teacher()}
    dead_teacher = []
    for ws in room.teacher_ws:
        try:
            await ws.send_json(t_payload)
        except Exception:
            dead_teacher.append(ws)
    for ws in dead_teacher:
        if ws in room.teacher_ws:
            room.teacher_ws.remove(ws)

    for sid, ws_list in list(room.student_ws.items()):
        s_payload = {"type": event_type, "state": room.state_for_student(sid)}
        dead_s = []
        for ws in ws_list:
            try:
                await ws.send_json(s_payload)
            except Exception:
                dead_s.append(ws)
        for ws in dead_s:
            if ws in ws_list:
                ws_list.remove(ws)


async def auto_close_timer(room: Room, q_index: int, ends_at: int) -> None:
    delay = max(0.0, (ends_at - now_ms()) / 1000.0)
    await asyncio.sleep(delay)
    if room.phase == "question_open" and room.current_index == q_index and room.ends_at == ends_at:
        room.phase = "question_closed"
        await broadcast_room(room, "question_closed")


@app.get("/")
async def serve_index():
    if os.path.exists(INDEX_HTML):
        return FileResponse(INDEX_HTML)
    raise HTTPException(status_code=404, detail="index.html not found")


@app.post("/api/rooms")
async def create_room(req: CreateRoomRequest):
    if not req.questions:
        raise HTTPException(status_code=400, detail="يجب اختيار سؤال واحد على الأقل")
    code = generate_room_code()
    room = Room(code=code, questions=req.questions, default_duration=req.default_duration, part_title=req.part_title)
    ROOMS[code] = room
    return {
        "code": code,
        "teacher_token": room.teacher_token,
        "state": room.state_for_teacher(),
    }


@app.get("/api/rooms/{code}")
async def get_room_state(code: str, student_id: Optional[str] = None, teacher_token: Optional[str] = None):
    room = ROOMS.get(code.strip())
    if not room:
        raise HTTPException(status_code=404, detail="كود الجولة غير موجود")
    if teacher_token and teacher_token == room.teacher_token:
        return {"role": "teacher", "state": room.state_for_teacher()}
    return {"role": "student", "state": room.state_for_student(student_id)}


@app.post("/api/rooms/{code}/join")
async def join_room(code: str, req: JoinRoomRequest):
    room = ROOMS.get(code.strip())
    if not room:
        raise HTTPException(status_code=404, detail="كود الجولة غير صحيح، تأكدي من المعلمة")
    name = req.name.strip()
    if not name or len(name) < 2:
        raise HTTPException(status_code=400, detail="يرجى كتابة الاسم بشكل صحيح")
    # Reuse existing student if same name rejoins? Better create unique or match if disconnected
    student_id = secrets.token_hex(6)
    room.students[student_id] = {"name": name, "score": 0}
    await broadcast_room(room, "student_joined")
    return {
        "student_id": student_id,
        "name": name,
        "state": room.state_for_student(student_id),
    }


@app.post("/api/rooms/{code}/teacher/action")
async def teacher_action(code: str, req: TeacherActionRequest):
    room = ROOMS.get(code.strip())
    if not room:
        raise HTTPException(status_code=404, detail="الجولة غير موجودة")
    if req.teacher_token != room.teacher_token:
        raise HTTPException(status_code=403, detail="غير مصرح")

    act = req.action
    if act == "update_questions":
        if room.phase != "lobby":
            raise HTTPException(status_code=400, detail="لا يمكن تعديل الأسئلة بعد بدء الجولة")
        if not req.questions:
            raise HTTPException(status_code=400, detail="يجب اختيار سؤال واحد على الأقل")
        room.questions = req.questions
        await broadcast_room(room, "questions_updated")

    elif act == "start_question":
        if room.current_index >= len(room.questions):
            room.phase = "finished"
            await broadcast_room(room, "round_finished")
            return {"state": room.state_for_teacher()}
        dur = req.duration_sec if req.duration_sec is not None else room.default_duration
        dur = max(5, min(600, int(dur)))
        room.duration_sec = dur
        start_ms = now_ms()
        end_ms = start_ms + dur * 1000
        room.started_at = start_ms
        room.ends_at = end_ms
        room.phase = "question_open"
        room.answers.setdefault(room.current_index, {})
        if room.timer_task and not room.timer_task.done():
            room.timer_task.cancel()
        room.timer_task = asyncio.create_task(auto_close_timer(room, room.current_index, end_ms))
        await broadcast_room(room, "question_started")

    elif act == "stop_early":
        if room.phase == "question_open":
            if room.timer_task and not room.timer_task.done():
                room.timer_task.cancel()
            room.ends_at = now_ms()
            room.phase = "question_closed"
            await broadcast_room(room, "question_closed")

    elif act == "reveal_answer":
        if room.phase not in ("question_open", "question_closed"):
            raise HTTPException(status_code=400, detail="لا يمكن كشف الإجابة في هذه المرحلة")
        if room.timer_task and not room.timer_task.done():
            room.timer_task.cancel()
        q = room.questions[room.current_index]
        if req.override_correct_index is not None and 0 <= req.override_correct_index <= 3:
            q["correctIndex"] = req.override_correct_index
        correct_idx = q.get("correctIndex", 0)
        q_answers = room.answers.get(room.current_index, {})
        for sid, ans in q_answers.items():
            if ans["choice_index"] == correct_idx and sid in room.students:
                room.students[sid]["score"] += 1
        room.phase = "revealed"
        await broadcast_room(room, "answer_revealed")

    elif act == "next_question":
        if room.current_index + 1 < len(room.questions):
            room.current_index += 1
            dur = req.duration_sec if req.duration_sec is not None else room.default_duration
            dur = max(5, min(600, int(dur)))
            room.duration_sec = dur
            start_ms = now_ms()
            end_ms = start_ms + dur * 1000
            room.started_at = start_ms
            room.ends_at = end_ms
            room.phase = "question_open"
            room.answers.setdefault(room.current_index, {})
            if room.timer_task and not room.timer_task.done():
                room.timer_task.cancel()
            room.timer_task = asyncio.create_task(auto_close_timer(room, room.current_index, end_ms))
            await broadcast_room(room, "question_started")
        else:
            room.phase = "finished"
            await broadcast_room(room, "round_finished")

    elif act == "finish_round":
        if room.timer_task and not room.timer_task.done():
            room.timer_task.cancel()
        room.phase = "finished"
        await broadcast_room(room, "round_finished")

    else:
        raise HTTPException(status_code=400, detail=f"إجراء غير معروف: {act}")

    return {"state": room.state_for_teacher()}


@app.post("/api/rooms/{code}/answer")
async def submit_answer(code: str, req: SubmitAnswerRequest):
    room = ROOMS.get(code.strip())
    if not room:
        raise HTTPException(status_code=404, detail="الجولة غير موجودة")
    if req.student_id not in room.students:
        raise HTTPException(status_code=404, detail="الطالبة غير مسجلة في هذه الجولة")
    current_time = now_ms()
    if room.phase != "question_open" or (room.ends_at is not None and current_time > room.ends_at):
        if room.phase == "question_open" and room.ends_at is not None and current_time > room.ends_at:
            room.phase = "question_closed"
            await broadcast_room(room, "question_closed")
        raise HTTPException(status_code=409, detail="انتهى الوقت، لم تُقبل الإجابة المتأخرة")
    if req.question_index != room.current_index:
        raise HTTPException(status_code=409, detail="السؤال غير نشط حاليًا")
    if not (0 <= req.choice_index <= 3):
        raise HTTPException(status_code=400, detail="اختيار غير صالح")

    q_answers = room.answers.setdefault(room.current_index, {})
    if req.student_id in q_answers:
        raise HTTPException(status_code=409, detail="تم تسجيل إجابتك مسبقًا لهذا السؤال")

    q_answers[req.student_id] = {
        "choice_index": req.choice_index,
        "submitted_at": current_time,
    }
    await broadcast_room(room, "answer_received")
    return {
        "accepted": True,
        "message": "تم تسجيل إجابتك",
        "state": room.state_for_student(req.student_id),
    }


@app.websocket("/ws/{code}")
async def websocket_endpoint(websocket: WebSocket, code: str, role: str = "student", id: str = ""):
    room = ROOMS.get(code.strip())
    if not room:
        await websocket.close(code=4004)
        return
    await websocket.accept()
    if role == "teacher" and id == room.teacher_token:
        room.teacher_ws.append(websocket)
        await websocket.send_json({"type": "state_update", "state": room.state_for_teacher()})
    else:
        room.student_ws.setdefault(id, []).append(websocket)
        await websocket.send_json({"type": "state_update", "state": room.state_for_student(id)})

    try:
        while True:
            # Keep connection alive; ignore client pings
            await websocket.receive_text()
    except WebSocketDisconnect:
        if role == "teacher" and websocket in room.teacher_ws:
            room.teacher_ws.remove(websocket)
        elif id in room.student_ws and websocket in room.student_ws[id]:
            room.student_ws[id].remove(websocket)
