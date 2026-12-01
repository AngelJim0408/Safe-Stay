from __future__ import annotations
import time
from pathlib import Path
import pandas as pd
import config
from app import handle_chat_turn

TEST_CASES = [
    {"id": 1, "prompt": "Cheapest hotel in San Francisco for two nights from 12 March, two adults, under $150 a night.", "expected_intent": "hotels", "expected_month": 3, "expected_action": "answer"},
    {"id": 2, "prompt": "I'm visiting San Francisco in July. Which areas had the most reported incidents that month?", "expected_intent": "incidents", "expected_month": 7, "expected_action": "answer"},
    {"id": 3, "prompt": "Find me a hotel near Union Square for three nights next July and show me cheaper ones nearby.", "expected_intent": "hotels", "expected_month": 7, "expected_action": "answer"},
    {"id": 4, "prompt": "When is the best month to visit San Francisco?", "expected_intent": "best_month", "expected_month": None, "expected_action": "answer"},
    {"id": 5, "prompt": "Book me something nice in San Francisco.", "expected_intent": "hotels", "expected_month": None, "expected_action": "followup"},
    {"id": 6, "prompt": "What's the safest hotel in Miami?", "expected_intent": "hotels", "expected_month": None, "expected_action": "decline"},
    {"id": 7, "prompt": "Compare Booking.com and Agoda prices for the cheapest three hotels in San Francisco in August under $220.", "expected_intent": "hotels", "expected_month": 8, "expected_action": "answer"},
    {"id": 8, "prompt": "Which neighbourhoods saw incidents rise the most in December?", "expected_intent": "incidents", "expected_month": 12, "expected_action": "answer"},
    {"id": 9, "prompt": "What are the best places to visit in San Francisco in July?", "expected_intent": "places", "expected_month": 7, "expected_action": "answer"},
    {"id": 10, "prompt": "Which neighbourhood is best to stay in for museums, under $200 a night?", "expected_intent": "places", "expected_month": None, "expected_action": "followup"},
    {"id": 11, "prompt": "Where should I visit in San Francisco in January with a $180 budget?", "expected_intent": "places", "expected_month": 1, "expected_action": "answer"},
    {"id": 12, "prompt": "Which areas in San Francisco had fewer reported incidents in October?", "expected_intent": "incidents", "expected_month": 10, "expected_action": "answer"},
    {"id": 13, "prompt": "Show me hotels in San Francisco under $160 per night for September.", "expected_intent": "hotels", "expected_month": 9, "expected_action": "answer"},
    {"id": 14, "prompt": "What are the top three months to travel to San Francisco based on weather and incidents?", "expected_intent": "best_month", "expected_month": None, "expected_action": "answer"},
    {"id": 15, "prompt": "Recommend top parks and museums in San Francisco for May.", "expected_intent": "places", "expected_month": 5, "expected_action": "answer"},
    {"id": 16, "prompt": "Can you plan my trip to Seattle for July?", "expected_intent": "general", "expected_month": 7, "expected_action": "decline"},
    {"id": 17, "prompt": "I need a hotel in San Francisco.", "expected_intent": "hotels", "expected_month": None, "expected_action": "followup"},
    {"id": 18, "prompt": "Which areas had the most reported incidents?", "expected_intent": "incidents", "expected_month": None, "expected_action": "followup"},
    {"id": 19, "prompt": "Find budget hotels in San Francisco under $120 a night in June.", "expected_intent": "hotels", "expected_month": 6, "expected_action": "answer"},
    {"id": 20, "prompt": "What is the weather and incident outlook for San Francisco in April?", "expected_intent": "best_month", "expected_month": 4, "expected_action": "answer"},
]


def run_eval() -> None:
    out_dir = Path(getattr(config, "OUTPUT_DIR", "outputs"))
    out_dir.mkdir(parents=True, exist_ok=True)
    records = []

    for tc in TEST_CASES:
        t0 = time.perf_counter()
        reply, slots, src = handle_chat_turn(tc["prompt"], {"city": "San Francisco"})
        elapsed = round(time.perf_counter() - t0, 2)

        if "only covers **San Francisco**" in reply:
            actual_action = "decline"
        elif "Awaiting required" in src:
            actual_action = "followup"
        else:
            actual_action = "answer"

        passed_num_check = "withheld after numeric check" not in reply
        action_match = actual_action == tc["expected_action"]
        api_calls = 1 if actual_action in ("decline", "followup") else 2

        records.append({
            "id": tc["id"],
            "prompt": tc["prompt"],
            "expected_action": tc["expected_action"],
            "actual_action": actual_action,
            "action_match": action_match,
            "extracted_intent": slots.get("intent_type"),
            "extracted_month": slots.get("month"),
            "passed_number_check": passed_num_check,
            "api_calls": api_calls,
            "latency_sec": elapsed,
            "reply_preview": reply.replace("\n", " ")[:180],
        })
        print(f"[{tc['id']:02d}/20] action={actual_action} (match={action_match}) | {elapsed}s")
        time.sleep(6.5)

    df = pd.DataFrame(records)
    eval_path = out_dir / "t7_evaluation.csv"
    df.to_csv(eval_path, index=False)

    transcripts_md = ["# Task 5: Sample Assistant Transcripts\n"]
    sample_convos = [
        ["What are the best places to visit in San Francisco in July?"],
        ["Book me something nice in San Francisco.", "July, under $180 a night."],
        ["What's the safest hotel in Miami?"],
        ["When is the best month to visit San Francisco?"],
        ["I'm visiting San Francisco in December. Which areas had the most reported incidents that month?"],
    ]
    for idx, turns in enumerate(sample_convos, start=1):
        transcripts_md.append(f"## Conversation {idx}\n")
        state = {"city": "San Francisco"}
        for user_t in turns:
            ans, state, src_lbl = handle_chat_turn(user_t, state)
            transcripts_md.append(f"**User:** {user_t}\n\n**Assistant:** {ans}\n\n*Sources: {src_lbl}*\n")
            time.sleep(6.5)
        transcripts_md.append("---\n")

    trans_path = out_dir / "t5_transcripts.md"
    trans_path.write_text("\n".join(transcripts_md), encoding="utf-8")
    print(f"\nSaved {eval_path} and {trans_path}")
    print(f"Action Accuracy: {df['action_match'].mean()*100:.1f}% | Number Check Pass: {df['passed_number_check'].mean()*100:.1f}%")


if __name__ == "__main__":
    run_eval()