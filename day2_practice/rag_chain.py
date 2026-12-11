# rag_chain.py - 기본 RAG 체인
# 흐름: 질문 → 벡터 검색(관련 문서 3개) → 프롬프트에 문서 주입 → LLM 답변 → 문자열로 변환

# .env 파일에 있는 AWS 자격 증명 등 환경 변수를 불러온다.
from dotenv import load_dotenv
# Bedrock 채팅 모델(Claude)과 임베딩 모델(Titan)을 LangChain에서 쓰기 위한 클래스.
from langchain_aws import ChatBedrockConverse, BedrockEmbeddings
# 벡터 DB(Chroma) 연결 클래스.
from langchain_chroma import Chroma
# 시스템/사용자 메시지 틀(프롬프트)을 만드는 클래스.
from langchain_core.prompts import ChatPromptTemplate
# LLM 응답 객체(AIMessage)를 순수 문자열로 바꾸는 파서.
from langchain_core.output_parsers import StrOutputParser
# 입력값을 그대로 다음 단계로 넘기는 역할(여기서는 질문 문자열 전달용).
from langchain_core.runnables import RunnablePassthrough

# .env를 읽어 환경 변수로 등록한다. 이 호출이 import 직후에 있어야 아래 클라이언트가 자격 증명을 찾을 수 있다.
load_dotenv()

# 답변을 생성하는 LLM. Claude Sonnet 4.5를 Bedrock(us-east-1)에서 호출한다.
# temperature=0 → 같은 질문에 대해 가장 확률 높은 답을 골라 응답이 매번 같도록 한다(사내 정책 답변에 적합).
llm = ChatBedrockConverse(
    model="us.anthropic.claude-sonnet-4-5-20250929-v1:0",
    region_name="us-east-1",
    temperature=0,
)
# 텍스트를 벡터로 바꾸는 임베딩 모델. 저장할 때와 검색할 때 반드시 같은 모델을 써야 한다.
embeddings = BedrockEmbeddings(
    model_id="amazon.titan-embed-text-v2:0",
    region_name="us-east-1",
)

# 이미 저장되어 있는 Chroma 컬렉션("sds_policies")을 ./chroma_db 폴더에서 연다.
# 검색 시 질문을 embeddings로 벡터화해서 이 컬렉션의 벡터들과 비교한다.
db = Chroma(
    collection_name="sds_policies",
    embedding_function=embeddings,
    persist_directory="./chroma_db",
)
# DB를 검색기(retriever)로 감싼다. k=3이므로 질문과 가장 가까운 문서 청크 3개를 가져온다.
retriever = db.as_retriever(search_kwargs={"k": 3})

# LLM에 보낼 프롬프트 틀.
# - system: 역할 지정, "사내 문서만 참고", "없으면 없다고 답함", "출처 표기" 규칙을 준다.
# - {context}: 검색된 문서 내용이 들어갈 자리.
# - human: 사용자의 질문이 {question} 자리에 들어간다.
prompt = ChatPromptTemplate.from_messages([
    ("system",
     "너는 삼성SDS 사내 정책 안내 어시스턴트야. 아래 사내 문서만 참고해 답해. "
     "문서에 없는 내용은 반드시 '사내 문서에서 찾을 수 없습니다'라고 답해. "
     "답변 끝에 참고한 문서를 '(출처: 파일명)' 형식으로 붙여.\n\n"
     "--- 사내 문서 ---\n{context}"),
    ("human", "{question}"),
])


# 검색된 문서 리스트(Document 객체들)를 프롬프트에 넣을 하나의 문자열로 합치는 함수.
# 각 문서 앞에 [출처 파일명]을 붙여서, LLM이 어느 문서에서 나온 내용인지 알 수 있게 한다.
# 문서 사이는 "---" 구분선으로 나눈다. metadata에 source가 없으면 "?"로 표시한다.
def format_docs(docs):
    return "\n\n---\n\n".join(
        f"[{d.metadata.get('source', '?')}] {d.page_content}" for d in docs
    )


# 전체 RAG 파이프라인. | 연산자로 단계를 차례로 연결한다.
rag_chain = (
    # 1단계: 입력 질문을 두 갈래로 나눈다.
    #   - context: 질문으로 retriever를 돌려 문서를 찾고, format_docs로 문자열로 만든다.
    #   - question: 질문 문자열을 그대로 통과시킨다(RunnablePassthrough).
    {"context": retriever | format_docs, "question": RunnablePassthrough()}
    # 2단계: {context, question} 딕셔너리를 프롬프트 틀에 채워 메시지 목록을 만든다.
    | prompt
    # 3단계: 완성된 메시지를 Claude에게 보내고 응답을 받는다.
    | llm
    # 4단계: 응답 객체에서 텍스트만 꺼내 문자열로 반환한다.
    | StrOutputParser()
)

# 이 파일을 직접 실행했을 때만 동작한다(다른 파일에서 import하면 실행되지 않음).
if __name__ == "__main__":
    # 예시 질문으로 체인을 실행하고 결과를 출력한다.
    print(rag_chain.invoke("클라우드운영팀 김하늘입니다. 연차 이월은 며칠까지 되나요?"))
