const IAM_LOGIN_URL = 'http://iam.bosc/iamgate/login.jsp'

export function redirectToIam(): void {
  window.location.replace(import.meta.env?.DEV ? '/' : IAM_LOGIN_URL)
}
