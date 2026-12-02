"""When the verifier is asked.

Keelgate's loop calls its verifier after every step, with the proposed answer or, when the model
has not proposed one, with none. A model verifier then costs one more model call per step.
``AnswerOnly`` asks the wrapped verifier only when there is an answer to judge, and lets any other
step through. The verdict is still recorded, so the Passport shows that the step was not checked.
"""

from keelgate.loop import Verdict, Verifier, VerifyRequest

NOT_CHECKED = "no answer was proposed in this step, so the verifier was not asked"


class AnswerOnly:
    def __init__(self, verifier: Verifier) -> None:
        self._verifier = verifier

    async def verify(self, request: VerifyRequest) -> Verdict:
        if request.final_answer is None:
            return Verdict.accept(NOT_CHECKED)
        return await self._verifier.verify(request)


__all__ = ["NOT_CHECKED", "AnswerOnly"]
