#include <stdio.h>
int main(){
	int n,i,a[100],sum=0;
	scanf("%d",&n);
	if(n<=0){printf("Invalid input\n");return 0;}
	for(i=0;i<=n;i++)   
		scanf("%d",&a[i]);
	for(i=0;i<n;i++) sum=sum+a[i];
	printf("%d\n",sum);
}
